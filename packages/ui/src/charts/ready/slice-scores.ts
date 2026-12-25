/**
 * The score of each category with its interval and the gate line (VIS-9).
 * The gate decides, and this chart only shows what it decided. Nothing is judged again here.
 */
import type { ReactNode } from 'react';
import type { Tone } from '../../components/StatusLabel';
import { formatNumber, formatShare } from '../../lib/format';
import { type ChartSpec, defineChart, type Mark, type MarkTone } from '../types';

export interface GateRule {
  rule: string;
  status: 'passed' | 'failed' | 'not_enough_cases' | 'not_measured' | 'skipped';
  detail: string;
  slice?: string | null;
  /** For a category: with 95% confidence, at least this share of all such cases passes. */
  value?: number | null;
  /** The floor that `value` has to reach. */
  limit?: number | null;
  next_step?: string | null;
}

/** What the module `evaluation` decided, as it came from the engine. */
export interface GateVerdict {
  status: 'passed' | 'not_passed' | 'not_measured' | 'out_of_date';
  summary: string;
  next_step?: string | null;
  rules?: readonly GateRule[];
}

export interface ScoredSlice {
  name: string;
  score: {
    cases: number;
    passed: number;
    rate: number | null;
    interval: { low: number; high: number } | null;
  };
}

export interface SliceScores {
  /** What was tested: "Claims triage, version 4". */
  subject: string;
  /** With its version: "Claims questions, version 3". */
  testSet: string;
  at: { from: string; to: string } | null;
  madeUp: boolean;
  slices: readonly ScoredSlice[];
  verdict: GateVerdict;
  /** Only categories with this text in their name. */
  find?: string;
  /** Only so many, the worst ones. */
  most?: number;
}

export interface JudgedSlice {
  slice: ScoredSlice;
  rule: GateRule | null;
}

/** The worst come first. */
const ORDER: readonly (GateRule['status'] | 'none')[] = [
  'failed',
  'not_enough_cases',
  'not_measured',
  'none',
  'passed',
  'skipped',
];

/** `label` stands in the picture, where a narrow window leaves little room. `note` says it whole. */
const WORDS: Record<GateRule['status'], { label: string; note: string; tone: MarkTone }> = {
  passed: { label: 'passes', note: 'passes', tone: 'good' },
  failed: { label: 'below', note: 'below the gate line', tone: 'bad' },
  not_enough_cases: {
    label: 'not enough cases',
    note: 'undecided, because there are not enough cases',
    tone: 'warn',
  },
  not_measured: { label: 'not measured', note: 'not measured', tone: 'warn' },
  skipped: { label: 'does not decide', note: 'does not decide', tone: 'muted' },
};

const GATE_TONE: Record<GateVerdict['status'], Tone> = {
  passed: 'good',
  not_passed: 'bad',
  not_measured: 'warn',
  out_of_date: 'warn',
};

/** Every category with the rule that judged it, the worst first. */
export function judgedSlices(data: Pick<SliceScores, 'slices' | 'verdict'>): JudgedSlice[] {
  const rules = new Map(
    (data.verdict.rules ?? []).flatMap((rule) =>
      rule.rule === 'slice_floor' && rule.slice != null ? [[rule.slice, rule] as const] : [],
    ),
  );
  const place = ({ rule }: JudgedSlice) => ORDER.indexOf(rule?.status ?? 'none');
  /** How far it is above its line. */
  const distance = ({ slice, rule }: JudgedSlice) =>
    (rule?.value ?? slice.score.rate ?? 0) - (rule?.limit ?? 0);
  return data.slices
    .map((slice) => ({ slice, rule: rules.get(slice.name) ?? null }))
    .sort((a, b) => place(a) - place(b) || distance(a) - distance(b));
}

export function shownSlices(data: SliceScores): JudgedSlice[] {
  const wanted = data.find?.trim().toLocaleLowerCase() ?? '';
  return judgedSlices(data)
    .filter(({ slice }) => slice.name.toLocaleLowerCase().includes(wanted))
    .slice(0, data.most);
}

/** The floor that most categories have. */
function commonFloor(slices: readonly JudgedSlice[]): number | null {
  const counts = new Map<number, number>();
  for (const { rule } of slices) {
    if (rule?.limit != null) counts.set(rule.limit, (counts.get(rule.limit) ?? 0) + 1);
  }
  let best: number | null = null;
  for (const [limit, count] of counts) {
    if (best === null || count > (counts.get(best) ?? 0)) best = limit;
  }
  return best;
}

export function sliceScoresChart(
  behind: (opened: JudgedSlice) => ReactNode,
): ChartSpec<SliceScores> {
  return defineChart<SliceScores>({
    id: 'slice-scores',
    question: 'Is every category good enough for a release?',
    // The words of the gate, and never other ones.
    headline: ({ verdict }) => ({
      finding: verdict.summary,
      action:
        verdict.status === 'passed'
          ? null
          : (verdict.next_step ??
            verdict.rules?.find((rule) => rule.status !== 'passed' && rule.next_step)?.next_step ??
            null),
      tone: GATE_TONE[verdict.status],
    }),
    source: (data) => {
      const shown = shownSlices(data).length;
      const notes = [
        'Each range starts at the share that the gate counts with: with 95% confidence, at least so many cases pass',
        ...(shown < data.slices.length
          ? [
              `${formatNumber(shown)} of ${formatNumber(data.slices.length)} categories, the weakest first`,
            ]
          : []),
      ];
      return {
        name: `Test of ${data.subject}`,
        datasetVersion: data.testSet,
        timeRange: data.at,
        sampleSize: data.slices.reduce((sum, slice) => sum + slice.score.cases, 0),
        unit: ['case', 'cases'],
        madeUp: data.madeUp,
        sampleNote: notes.join('. '),
      };
    },
    plot: (data) => {
      const shown = shownSlices(data);
      const floor = commonFloor(judgedSlices(data));
      return {
        kind: 'interval',
        horizontal: true,
        x: { label: 'Category', kind: 'category' },
        y: {
          label: 'Share of cases that pass',
          kind: 'number',
          domain: [0, 1],
          format: (share) => formatShare(share),
        },
        series: [
          {
            id: 'score',
            name: 'Score',
            marks: shown.map(({ slice, rule }): Mark => {
              const { score } = slice;
              const words = rule && WORDS[rule.status];
              const hasOwn = rule?.limit != null && rule.limit !== floor;
              const own = hasOwn
                ? `. This category has its own line at ${formatShare(rule.limit)}`
                : '';
              const rate = score.rate === null ? 'no cases' : formatShare(score.rate);
              const label =
                words &&
                (hasOwn ? `${words.label} (line ${formatShare(rule.limit)})` : words.label);
              return {
                id: slice.name,
                x: slice.name,
                y: score.rate,
                low: rule?.value ?? score.interval?.low ?? null,
                high: score.interval?.high ?? null,
                count: score.cases,
                label: label ? `${rate}, ${label}` : rate,
                ...(words ? { tone: words.tone, note: `${words.note}${own}` } : {}),
              };
            }),
          },
        ],
        ...(floor === null
          ? {}
          : {
              references: [{ axis: 'y', at: floor, label: `Gate line, ${formatShare(floor)}` }],
            }),
      };
    },
    behind: ({ index }, data) => {
      const opened = shownSlices(data)[index];
      return opened ? behind(opened) : null;
    },
  });
}
