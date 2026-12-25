/** How long the rows are, and which of them the length limit cuts (VIS-5). */
import type { ReactNode } from 'react';
import { formatNumber, plural } from '../../lib/format';
import { defineChart, type ChartSpec, type MarkTone } from '../types';

/** What the limit does to a row. The training cuts a long row at its end. */
export type RowFate = 'whole' | 'answer_cut' | 'no_answer';
type Fates = Readonly<Record<RowFate, number>>;

/** The answer of `GET /projects/token-lengths` fits, with the names of the version and the model. */
export interface RowLengths {
  dataset: string;
  model: string;
  /** The most tokens that the model takes, when it is known. */
  contextLength: number | null;
  madeUp: boolean;
  /** The length limit, in tokens. */
  limit: number;
  longest: number;
  rows: Fates;
  /** The shortest first. The limit is always a border between two of them. */
  groups: ReadonlyArray<{ at_least: number; at_most: number; rows: Fates }>;
  rows_total: number;
  rows_counted: number;
  /** 1 when every row was counted, 10 for each tenth row. */
  step: number;
}

export const FATES: ReadonlyArray<{ id: RowFate; name: string; tone: MarkTone }> = [
  { id: 'whole', name: 'Kept whole', tone: 'normal' },
  { id: 'answer_cut', name: 'End of the answer cut', tone: 'warn' },
  { id: 'no_answer', name: 'Document text cut, no answer left', tone: 'bad' },
];

/** The rows behind a bar, or all rows with one fate when `atLeast` is left out. */
export interface LongRows {
  fate: RowFate;
  limit: number;
  atLeast?: number;
  atMost?: number;
}

export function rowLengthsChart(behind: (wanted: LongRows) => ReactNode): ChartSpec<RowLengths> {
  return defineChart<RowLengths>({
    id: 'row-lengths',
    question: 'Will long rows lose their answer?',
    headline: (data) => {
      const { whole, answer_cut, no_answer } = data.rows;
      const cut = answer_cut + no_answer;
      const about = data.step > 1 ? 'About ' : '';
      const number = (rows: number) => formatNumber(rows * data.step);
      const limit = `${formatNumber(data.limit)} tokens`;
      if (cut === 0) {
        return {
          finding: `No row is cut: the longest has ${formatNumber(data.longest)} tokens, and the limit is ${formatNumber(data.limit)}`,
          action: null,
          tone: 'good',
        };
      }
      const tooLongForModel = data.contextLength !== null && data.longest > data.contextLength;
      const action = tooLongForModel
        ? `Shorten the longest rows. ${data.model} takes at most ${formatNumber(data.contextLength)} tokens.`
        : `Raise the limit to ${formatNumber(data.longest)} tokens to keep every row, or shorten the long ones.`;
      if (whole === 0) {
        return {
          finding:
            answer_cut === 0
              ? `Training would be pointless: in every row the question and its document text fill the limit of ${limit}`
              : `Training would be pointless: every row is longer than the limit of ${limit}`,
          action,
          tone: 'bad',
        };
      }
      const parts = [
        answer_cut > 0 && `${number(answer_cut)} lose the end of the answer`,
        no_answer > 0 && `${number(no_answer)} lose all of it`,
      ].filter(Boolean);
      return {
        finding: `${about}${number(cut)} of ${plural((whole + cut) * data.step, 'row', 'rows')} are longer than ${limit}: ${parts.join(', and ')}`,
        action,
        tone: no_answer > 0 ? 'bad' : 'warn',
      };
    },
    source: (data) => ({
      name: `Rows as ${data.model} reads them`,
      datasetVersion: data.dataset,
      timeRange: null,
      sampleSize: data.rows_counted,
      unit: ['row', 'rows'],
      madeUp: data.madeUp,
      ...(data.step > 1
        ? {
            sampleNote: `An even sample: ${formatNumber(data.rows_counted)} of ${formatNumber(data.rows_total)} rows`,
          }
        : {}),
    }),
    plot: (data) => {
      const border = data.groups.findIndex((group) => group.at_most === data.limit);
      return {
        kind: 'bar',
        stacked: true,
        x: { label: 'Tokens per row', kind: 'category' },
        y: { label: 'Rows', kind: 'number' },
        series: FATES.filter((fate) => fate.id === 'whole' || data.rows[fate.id] > 0).map(
          (fate) => ({
            ...fate,
            marks: data.groups.map((group, at) => ({
              x: groupName(data, at),
              y: group.rows[fate.id],
            })),
          }),
        ),
        references:
          border < 0
            ? []
            : [{ axis: 'x', at: border + 0.5, label: `Cut-off ${formatNumber(data.limit)}` }],
      };
    },
    behind: ({ series, index }, data) => {
      const group = data.groups[index];
      return behind({
        fate: series.id as RowFate,
        limit: data.limit,
        ...(group ? { atLeast: group.at_least, atMost: group.at_most } : {}),
      });
    },
  });
}

/** The last group can be far wider than the others, so it says where it starts. */
function groupName(data: RowLengths, at: number): string {
  const [first, group, last] = [data.groups[0], data.groups[at], data.groups.length - 1];
  if (!first || !group) return '';
  const isWide = at === last && at > 0 && group.at_most - group.at_least > 2 * first.at_most;
  return isWide
    ? `over ${formatNumber(group.at_least - 1)}`
    : `up to ${formatNumber(group.at_most)}`;
}
