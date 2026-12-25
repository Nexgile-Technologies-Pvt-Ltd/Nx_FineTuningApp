/** Which cases a candidate fixed, broke or left as they were, against the live version (VIS-10). */
import type { ReactNode } from 'react';
import type { Tone } from '../../components/StatusLabel';
import { formatNumber, plural } from '../../lib/format';
import { type ChartSpec, defineChart, type Mark, type Series } from '../types';

/** The comparison of the module `evaluation`, as it came from the engine. */
export interface CaseComparison {
  difference: 'better' | 'worse' | 'no_clear_difference' | 'not_enough_cases' | 'not_comparable';
  cases: number;
  fixed: number;
  broken: number;
  both_passed: number;
  both_failed: number;
  detail: string;
}

export interface CaseChanges {
  subject: string;
  /** The version that is compared with: "Claims triage, version 3". */
  live: string;
  testSet: string;
  at: { from: string; to: string } | null;
  madeUp: boolean;
  all: CaseComparison;
  slices: readonly { name: string; comparison: CaseComparison | null }[];
  find?: string;
  most?: number;
}

export type CaseChange = 'broken' | 'fixed' | 'unchanged';

const CHANGES: ReadonlyArray<
  Omit<Series, 'marks' | 'id'> & { id: CaseChange; count: (of: CaseComparison) => number }
> = [
  // The broken cases stand at the axis, because there their lengths compare best.
  { id: 'broken', name: 'Broken', tone: 'bad', count: (it) => it.broken },
  { id: 'fixed', name: 'Fixed', tone: 'good', count: (it) => it.fixed },
  {
    id: 'unchanged',
    name: 'Unchanged',
    muted: true,
    count: (it) => it.both_passed + it.both_failed,
  },
];

const TONES: Record<CaseComparison['difference'], Tone> = {
  better: 'good',
  worse: 'bad',
  no_clear_difference: 'info',
  not_enough_cases: 'warn',
  not_comparable: 'warn',
};

type Compared = { name: string; comparison: CaseComparison };

/** Those with the most broken cases come first. */
export function shownChanges(data: CaseChanges): Compared[] {
  const wanted = data.find?.trim().toLocaleLowerCase() ?? '';
  return data.slices
    .flatMap(({ name, comparison }) =>
      comparison && comparison.cases > 0 && name.toLocaleLowerCase().includes(wanted)
        ? [{ name, comparison }]
        : [],
    )
    .sort(
      (a, b) =>
        b.comparison.broken - a.comparison.broken || a.comparison.fixed - b.comparison.fixed,
    )
    .slice(0, data.most);
}

export function caseChangesChart(
  behind: (change: CaseChange, slice: string, count: number) => ReactNode,
): ChartSpec<CaseChanges> {
  return defineChart<CaseChanges>({
    id: 'case-changes',
    question: 'What gets better and what gets worse than with the live version?',
    // The sentence of the comparison itself, so that no other one can contradict it.
    headline: ({ all }) => ({
      finding: all.detail,
      action:
        all.broken === 0
          ? null
          : all.broken === 1
            ? 'Look at the broken case.'
            : `Look at the ${formatNumber(all.broken)} broken cases.`,
      tone: TONES[all.difference],
    }),
    source: (data) => {
      const shown = shownChanges(data).length;
      return {
        name: `${data.subject} against ${data.live}, on the same cases`,
        datasetVersion: data.testSet,
        timeRange: data.at,
        sampleSize: data.all.cases,
        unit: ['case', 'cases'],
        madeUp: data.madeUp,
        ...(shown < data.slices.length
          ? {
              sampleNote: `${formatNumber(shown)} of ${plural(data.slices.length, 'category', 'categories')}, those with the most broken cases first`,
            }
          : {}),
      };
    },
    plot: (data) => {
      const shown = shownChanges(data);
      return {
        kind: 'bar',
        horizontal: true,
        stacked: true,
        x: { label: 'Category', kind: 'category' },
        y: { label: 'Cases', kind: 'number', format: (count) => formatNumber(count) },
        series: CHANGES.map(({ count, ...series }) => ({
          ...series,
          marks: shown.map(({ name, comparison }): Mark => {
            const found = count(comparison);
            return {
              id: name,
              x: name,
              y: found,
              count: found,
              ...(series.id === 'unchanged'
                ? {
                    note: `${formatNumber(comparison.both_passed)} pass and ${formatNumber(comparison.both_failed)} fail with both`,
                  }
                : {}),
            };
          }),
        })),
      };
    },
    behind: ({ series, mark, index }, data) => {
      const opened = shownChanges(data)[index];
      return opened ? behind(series.id as CaseChange, opened.name, mark.y ?? 0) : null;
    },
  });
}
