/**
 * How closely a student follows its teacher, by category and by training step (VIS-12).
 *
 * Agreement is not quality. Where the teacher is often wrong, a student that agrees with it has
 * learned its mistakes, and the headline says so.
 */
import type { ReactNode } from 'react';
import { formatNumber, formatShare, plural } from '../../lib/format';
import { type ChartSpec, defineChart, type Headline, type Mark } from '../types';

/** The four numbers add up to `cases`. */
export interface Agreement {
  cases: number;
  both_right: number;
  both_wrong: number;
  only_student: number;
  only_teacher: number;
}

export interface AgreementSlice extends Agreement {
  name: string;
  enough_cases: boolean;
}

export interface AgreementData {
  /** "v3". */
  student: string;
  teacher: string;
  /** With its version: "Claims questions, version 3". */
  testSet: string;
  overall: Agreement;
  slices: readonly AgreementSlice[];
  madeUp: boolean;
}

export type AgreementPart = 'both_right' | 'both_wrong' | 'only_teacher' | 'only_student';

/** What the measure is called, and what it means. Both stand on the screen. */
export const SAME_RESULT = {
  name: 'Same result',
  meaning:
    '“Same result” is the share of test cases that the student and the teacher both get right, or both get wrong.',
} as const;

export const TEACHER_FOLLOWED = {
  name: 'Likelihood of the teacher’s answers',
  meaning:
    '“Likelihood of the teacher’s answers” says how likely the student finds each next token of answers that the teacher wrote and the student never learned from: 100% means that it would write exactly the same.',
} as const;

export const SAME_FIRST_CHOICE = {
  name: 'Same first choice',
  meaning:
    '“Same first choice” is the share of tokens where the student and the teacher would write the same one next.',
} as const;

/** From this share of wrong answers on, agreeing with the teacher is a problem (proposed). */
export const OFTEN_WRONG = 0.2;

export const PARTS: readonly { id: AgreementPart; name: string; colour: number }[] = [
  { id: 'both_right', name: 'Both right', colour: 0 },
  { id: 'both_wrong', name: 'Both wrong', colour: 1 },
  { id: 'only_teacher', name: 'Only the teacher right', colour: 2 },
  { id: 'only_student', name: 'Only the student right', colour: 3 },
];

const ALL = 'All cases';
const share = (count: number, { cases }: Agreement) => (cases === 0 ? 0 : count / cases);

export const sameResult = (part: Agreement) => share(part.both_right + part.both_wrong, part);
export const teacherWrong = (part: Agreement) => part.both_wrong + part.only_student;

/** The teacher is often wrong here, and the student makes most of these mistakes too. */
export function copiesMistakes(part: Agreement): boolean {
  const wrong = teacherWrong(part);
  return share(wrong, part) >= OFTEN_WRONG && part.both_wrong >= wrong / 2;
}

/** Where agreement is a problem, the most copied mistakes first. */
export function copiedIn(data: Pick<AgreementData, 'slices'>): AgreementSlice[] {
  return data.slices
    .filter((slice) => slice.enough_cases && copiesMistakes(slice))
    .toSorted((a, b) => share(b.both_wrong, b) - share(a.both_wrong, a));
}

function agreementHeadline(data: AgreementData): Headline {
  const { overall } = data;
  const same = formatShare(sameResult(overall));
  const copied = copiedIn(data);
  const worst: (Agreement & { name?: string }) | undefined =
    copied[0] ?? (copiesMistakes(overall) ? overall : undefined);
  if (worst) {
    const where = worst.name ? `For “${worst.name}”` : 'Here';
    const others =
      copied.length > 1
        ? ` The same holds for ${plural(copied.length - 1, 'other category', 'other categories')}.`
        : '';
    return {
      finding: `${where} it is a problem that the student agrees with the teacher: the teacher is wrong in ${formatNumber(teacherWrong(worst))} of ${plural(worst.cases, 'case', 'cases')}, and the student makes ${formatNumber(worst.both_wrong)} of these mistakes too.${others}`,
      action: 'Correct these answers of the teacher, or let experts write them, and train again.',
      tone: 'bad',
    };
  }
  const judged = data.slices.filter((slice) => slice.enough_cases);
  const least = judged.toSorted((a, b) => sameResult(a) - sameResult(b))[0];
  const furthest =
    least && judged.length > 1
      ? `, and least often for “${least.name}” (${formatShare(sameResult(least))})`
      : '';
  return {
    finding: `The student gets the same result as the teacher in ${same} of the cases${furthest}`,
    action: null,
    tone: 'info',
  };
}

export interface OpenedAgreement {
  part: AgreementPart;
  /** Null for all cases. */
  slice: string | null;
}

/** All cases first, then the categories where they agree least. */
function rows(data: AgreementData): (Agreement & { name: string; enough_cases: boolean })[] {
  return [
    { ...data.overall, name: ALL, enough_cases: true },
    ...data.slices.toSorted((a, b) => sameResult(a) - sameResult(b)),
  ];
}

export function teacherAgreementChart(
  behind: (opened: OpenedAgreement) => ReactNode,
): ChartSpec<AgreementData> {
  return defineChart<AgreementData>({
    id: 'teacher-agreement',
    question: 'Do the student and its teacher get the same cases right?',
    headline: agreementHeadline,
    source: (data) => {
      const few = data.slices.filter((slice) => !slice.enough_cases).map((slice) => slice.name);
      return {
        name: `Tests of ${data.student} and ${data.teacher}`,
        datasetVersion: data.testSet,
        timeRange: null,
        sampleSize: data.overall.cases,
        unit: ['case', 'cases'],
        madeUp: data.madeUp,
        sampleNote: [
          SAME_RESULT.meaning,
          ...(few.length > 0 ? [`Too few cases to judge: ${few.join(', ')}`] : []),
        ],
      };
    },
    plot: (data) => ({
      kind: 'bar',
      stacked: true,
      horizontal: true,
      x: { label: 'Category', kind: 'category' },
      y: {
        label: 'Share of the cases',
        kind: 'number',
        domain: [0, 1],
        format: (value) => formatShare(value),
      },
      counted: ['case', 'cases'],
      series: PARTS.map(({ id, name, colour }) => ({
        id,
        name,
        colour,
        marks: rows(data).map((row): Mark => {
          const isCopied = id === 'both_wrong' && row.enough_cases && copiesMistakes(row);
          return {
            id: row.name,
            x: row.name,
            y: share(row[id], row),
            count: row[id],
            ...(isCopied
              ? { note: 'the student copies mistakes of the teacher' }
              : row.enough_cases
                ? {}
                : { note: 'too few cases to judge' }),
          };
        }),
      })),
    }),
    behind: ({ series, mark, index }) =>
      behind({ part: series.id as AgreementPart, slice: index === 0 ? null : String(mark.x) }),
  });
}

// --- By training step -----------------------------------------------------------------------------

export interface TeacherSteps {
  /** The training: "Sample distillation". */
  name: string;
  /** Empty when the teacher scored the words of the student, and wrote no answers itself. */
  steps: readonly { step: number; likelihood: number; is_result: boolean }[];
  /** Only a teacher that gives token scores allows it. */
  tokenSteps: readonly { step: number; same: number; is_result: boolean }[];
  /** How many answers each check used. */
  heldBackRows: number | null;
  /** Answers that people wrote are among them. */
  hasExpertRows: boolean;
  madeUp: boolean;
}

const keptNote = (it: { is_result: boolean }): Partial<Mark> =>
  it.is_result ? { tone: 'good', note: 'this student was kept' } : {};

/** So little is not called a change. */
const NOTABLE = 0.01;

function stepsHeadline({ steps, tokenSteps }: TeacherSteps): Headline {
  const isWritten = steps.length > 0;
  const all = (
    isWritten
      ? steps.map(({ likelihood, ...step }) => ({ ...step, closeness: likelihood }))
      : tokenSteps.map(({ same, ...step }) => ({ ...step, closeness: same }))
  ).toSorted((a, b) => a.step - b.step);
  const [first, last] = [all[0], all.at(-1)];
  const best = all.toSorted((a, b) => b.closeness - a.closeness)[0];
  if (!first || !last || !best) {
    return { finding: 'The training has not checked the student yet', action: null, tone: 'quiet' };
  }
  const kept = all.find((it) => it.is_result);
  const at = (step: { closeness: number }) => formatShare(step.closeness);
  if (all.length > 1 && best.closeness - first.closeness < NOTABLE) {
    return {
      finding: `The student has not come closer to its teacher: ${at(first)} at step ${formatNumber(first.step)}, and ${at(last)} at step ${formatNumber(last.step)}`,
      action: 'Look at the training loss, and try a higher learning rate.',
      tone: 'warn',
    };
  }
  if (best.closeness - last.closeness >= NOTABLE) {
    const isKept = kept?.step === best.step;
    return {
      finding: `The student came closest to its teacher at step ${formatNumber(best.step)} (${at(best)}), and then moved away again${isKept ? '. The student of this step was kept' : ''}`,
      action:
        kept && !isKept
          ? `The student of step ${formatNumber(kept.step)} was kept. Compare it with step ${formatNumber(best.step)}.`
          : null,
      tone: isKept ? 'good' : 'warn',
    };
  }
  const before = all.at(-2);
  const isRising = before !== undefined && last.closeness - before.closeness >= NOTABLE;
  return {
    finding:
      all.length === 1
        ? isWritten
          ? `The student finds each token of the teacher’s answers ${at(last)} likely`
          : `The student and its teacher would write the same next token ${at(last)} of the time`
        : `The student came closer to its teacher, from ${at(first)} to ${at(last)}${isRising ? ', and it was still coming closer at the end' : ''}`,
    action: isRising ? 'Train for more steps.' : null,
    tone: 'info',
  };
}

export function teacherStepsChart(behind: (step: number) => ReactNode): ChartSpec<TeacherSteps> {
  return defineChart<TeacherSteps>({
    id: 'teacher-steps',
    question: 'Did the student come closer to its teacher during the training?',
    headline: stepsHeadline,
    source: (data) => ({
      name: `Checks of ${data.name}`,
      datasetVersion: null,
      timeRange: null,
      sampleSize: data.heldBackRows ?? 0,
      unit:
        data.steps.length > 0
          ? ['held-back answer', 'held-back answers']
          : ['held-back question', 'held-back questions'],
      madeUp: data.madeUp,
      sampleNote: [
        ...(data.steps.length > 0 ? [TEACHER_FOLLOWED.meaning] : []),
        ...(data.tokenSteps.length > 0 ? [SAME_FIRST_CHOICE.meaning] : []),
        ...(data.hasExpertRows
          ? ['Some of the held-back answers may come from people, and not from the teacher']
          : []),
      ],
    }),
    plot: (data) => ({
      kind: 'line',
      x: { label: 'Training step', kind: 'number', format: (step) => formatNumber(step) },
      y: {
        label: 'Closeness to the teacher',
        kind: 'number',
        domain: [0, 1],
        format: (value) => formatShare(value),
      },
      series: [
        {
          id: 'likelihood',
          name: TEACHER_FOLLOWED.name,
          marks: data.steps.map((it): Mark => ({ x: it.step, y: it.likelihood, ...keptNote(it) })),
        },
        {
          id: 'same-first-choice',
          name: SAME_FIRST_CHOICE.name,
          marks: data.tokenSteps.map((it): Mark => ({ x: it.step, y: it.same, ...keptNote(it) })),
        },
      ].filter((one) => one.marks.length > 0),
    }),
    behind: ({ mark }) => behind(Number(mark.x)),
  });
}
