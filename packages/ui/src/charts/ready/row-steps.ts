/** The way from documents to approved rows, and why items were lost on it (VIS-6). */
import type { ReactNode } from 'react';
import { formatNumber, formatShare, plural } from '../../lib/format';
import { defineChart, type ChartSpec, type Mark } from '../types';

export type CountedUnit = 'document' | 'passage' | 'row';

const UNITS: Record<CountedUnit, readonly [one: string, many: string]> = {
  document: ['document', 'documents'],
  passage: ['passage', 'passages'],
  row: ['row', 'rows'],
};

export interface RowStepLoss {
  id: string;
  reason: string;
  count: number;
  /** Items that the step has not looked at yet. They are not lost. */
  is_waiting?: boolean;
}

/** `start` is always `left` and the losses together. */
export interface RowStep {
  module: string;
  id: string;
  title: string;
  /** Each step counts one unit. One document can give many passages, and a passage many rows. */
  unit: CountedUnit;
  start: number;
  left: number;
  losses: readonly RowStepLoss[];
}

export interface RowSteps {
  /** The dataset version, or null for all data of the model line. */
  dataset: string | null;
  line: string;
  madeUp: boolean;
  steps: readonly RowStep[];
}

/** From this share on, a loss is worth a look (proposed). */
const LARGE = 0.2;

interface Bar {
  step: RowStep;
  loss: RowStepLoss | null;
  /** Two steps can lose items for the same reason, so the second one names its step. */
  name: string;
}

function bars(data: RowSteps): Bar[] {
  const seen = new Set<string>();
  const once = (name: string, step: RowStep) => {
    const own = seen.has(name) ? `${name} (${step.title})` : name;
    seen.add(own);
    return own;
  };
  return data.steps.flatMap((step) => [
    { step, loss: null, name: once(step.title, step) },
    ...step.losses.map((loss) => ({
      step,
      loss,
      name: once(loss.is_waiting ? loss.reason : `Lost: ${loss.reason}`, step),
    })),
  ]);
}

const amount = (count: number, unit: CountedUnit) => plural(count, ...UNITS[unit]);

export function rowStepsChart(
  behind: (step: RowStep, loss: RowStepLoss | null) => ReactNode,
): ChartSpec<RowSteps> {
  return defineChart<RowSteps>({
    id: 'row-steps',
    question: 'Where are documents and rows lost?',
    headline: (data) => {
      const last = data.steps.at(-1);
      const largest = largestLoss(data);
      if (!last) return { finding: 'Nothing was counted yet', action: null, tone: 'quiet' };
      const empty = data.steps.find((step) => step.left === 0);
      if (empty) {
        const lost = empty.losses.filter((loss) => !loss.is_waiting);
        if (lost.length < empty.losses.length || empty.start === 0) {
          return {
            finding: `Nothing has come out of “${empty.title}” yet`,
            action: null,
            tone: 'quiet',
          };
        }
        return {
          finding: `Nothing is left after “${empty.title}”: all ${amount(empty.start, empty.unit)} were lost`,
          action: `Open the ${amount(lost[0]?.count ?? 0, empty.unit)} lost to “${lost[0]?.reason}”.`,
          tone: 'bad',
        };
      }
      const share = formatShare(last.left / last.start);
      const finding = `${formatNumber(last.left)} of ${amount(last.start, last.unit)} stay after “${last.title}” (${share})`;
      if (!largest) return { finding: `${finding}. Nothing was lost`, action: null, tone: 'good' };
      const { step, loss } = largest;
      const lost = `${amount(loss.count, step.unit)} at “${step.title}”: ${loss.reason}`;
      const isLarge = loss.count / step.start >= LARGE;
      return {
        finding: `${finding}. The largest loss is ${lost}`,
        action: isLarge ? `Look at these ${amount(loss.count, step.unit)} first.` : null,
        tone: isLarge ? 'warn' : 'info',
      };
    },
    source: (data) => {
      const first = data.steps[0];
      return {
        name: `All steps of ${data.line}`,
        datasetVersion: data.dataset,
        timeRange: null,
        sampleSize: first?.start ?? 0,
        unit: UNITS[first?.unit ?? 'document'],
        madeUp: data.madeUp,
      };
    },
    plot: (data) => {
      const largest = largestLoss(data);
      return {
        kind: 'bar',
        horizontal: true,
        x: { label: 'Step', kind: 'category' },
        y: {
          label: 'Share of what came into the step',
          kind: 'number',
          domain: [0, 1],
          format: (value) => formatShare(value),
        },
        series: [
          {
            id: 'steps',
            name: 'Share of the step',
            marks: bars(data).map(({ step, loss, name }): Mark => {
              const count = loss ? loss.count : step.left;
              return {
                id: `${step.module}/${step.id}/${loss?.id ?? ''}`,
                x: name,
                y: step.start === 0 ? null : count / step.start,
                ...(loss
                  ? {
                      label: loss.is_waiting ? formatNumber(count) : `−${formatNumber(count)}`,
                      note: `${amount(count, step.unit)} ${
                        loss.is_waiting
                          ? 'still wait'
                          : loss === largest?.loss
                            ? 'lost, the largest loss'
                            : 'lost'
                      }`,
                      tone: loss === largest?.loss ? 'warn' : 'muted',
                    }
                  : {
                      label: `${formatNumber(count)} of ${amount(step.start, step.unit)}`,
                      note: `${formatNumber(count)} of ${amount(step.start, step.unit)} stay`,
                    }),
              };
            }),
          },
        ],
      };
    },
    behind: ({ index }, data) => {
      const bar = bars(data)[index];
      return bar ? behind(bar.step, bar.loss) : null;
    },
  });
}

export function largestLoss(
  data: Pick<RowSteps, 'steps'>,
): { step: RowStep; loss: RowStepLoss } | null {
  let found: { step: RowStep; loss: RowStepLoss } | null = null;
  for (const step of data.steps) {
    for (const loss of step.losses) {
      if (loss.is_waiting) continue;
      if (!found || loss.count / step.start > found.loss.count / found.step.start) {
        found = { step, loss };
      }
    }
  }
  return found;
}
