import { type Schemas, unwrap } from '@nexgile/api-client';
import { formatShare, StatusLabel } from '@nexgile/ui';
import { engine } from '../../../app/engine';

export type Overview = Schemas['CategoryOverview'];
export type Category = Schemas['CategoryInfo'];
export type Assignment = Schemas['Assignment'];
export type Choice = Schemas['CategoryChoice'];

const DECIDED: Record<NonNullable<Assignment['decided_by']>, string> = {
  hand: 'By a person',
  folder: 'By a folder rule',
  model: 'By the model',
};

/** Where a document is, or why it waits. Always in words. */
export function AssignmentState({ row }: { row: Assignment }) {
  return row.status === 'assigned' ? (
    <StatusLabel tone="good">{row.decided_by ? DECIDED[row.decided_by] : 'Sorted'}</StatusLabel>
  ) : (
    <StatusLabel tone="warn">{row.review_reason_title ?? 'Waiting'}</StatusLabel>
  );
}

export function choiceText(choice: Choice | null): string {
  if (!choice) return 'none';
  return choice.confidence === null
    ? choice.name
    : `${choice.name} (${formatShare(choice.confidence)})`;
}

export function options(categories: readonly Category[]) {
  return categories.map((row) => ({ value: row.id, label: row.name }));
}

export function loadOverview(projectId: string, signal: AbortSignal): Promise<Overview> {
  return unwrap(
    engine.GET('/api/v1/curation/categories', {
      params: { query: { project_id: projectId } },
      signal,
    }),
  );
}

export async function assign(projectId: string, documentIds: string[], categoryId: string | null) {
  await unwrap(
    engine.POST('/api/v1/curation/assignments', {
      body: { project_id: projectId, document_ids: documentIds, category_id: categoryId },
    }),
  );
}
