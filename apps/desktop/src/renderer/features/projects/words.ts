import type { Schemas } from '@nexgile/api-client';
import { formatMoney } from '@nexgile/ui';

export type Project = Schemas['ProjectView'];
export type Line = Schemas['ModelLineView'];
export type Stage = Schemas['Stage'];

/** The eight steps of a model line, in order and in the words of docs/images/model-line-lifecycle.png. */
export const STAGES: ReadonlyArray<{ id: Stage; label: string }> = [
  { id: 'connect', label: 'Connect' },
  { id: 'curate', label: 'Curate' },
  { id: 'build_dataset', label: 'Build dataset' },
  { id: 'train', label: 'Train' },
  { id: 'evaluate', label: 'Evaluate' },
  { id: 'approve', label: 'Approve' },
  { id: 'serve', label: 'Serve' },
  { id: 'monitor', label: 'Monitor' },
];

export function stageLabel(stage: Stage): string {
  const at = STAGES.findIndex((one) => one.id === stage);
  return `${at + 1} of ${STAGES.length}: ${STAGES[at]?.label ?? stage}`;
}

/** The project is in every address, so that a link always opens the right one. */
export function linePath(line: { id: string; project_id: string }): string {
  return `/projects/lines/${encodeURIComponent(line.id)}?project=${encodeURIComponent(line.project_id)}`;
}

export function projectPath(projectId: string): string {
  return `/projects?project=${encodeURIComponent(projectId)}`;
}

export function money(value: Schemas['Money'] | null): string {
  return value ? formatMoney(Number(value.amount_micros), value.currency) : 'not set';
}
