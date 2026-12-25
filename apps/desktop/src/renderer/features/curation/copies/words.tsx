import { type Schemas, unwrap } from '@nexgile/api-client';
import { formatNumber, StatusLabel } from '@nexgile/ui';
import { engine } from '../../../app/engine';

export type Overview = Schemas['DuplicateOverview'];
export type Limits = Schemas['DuplicateLimits'];
export type Group = Schemas['DuplicateGroup'];
export type Copy = Schemas['DuplicateDocument'];

/** What happens to a document of a group. Always in words. */
export function CopyState({ row }: { row: Copy }) {
  switch (row.state) {
    case 'keep':
      return <StatusLabel tone="good">Stays</StatusLabel>;
    case 'kept_by_hand':
      return <StatusLabel tone="good">Stays, chosen by a person</StatusLabel>;
    case 'suggested':
      return <StatusLabel tone="info">Suggested for removal</StatusLabel>;
    case 'removed':
      return <StatusLabel tone="quiet">Removed</StatusLabel>;
    case 'look':
      return <StatusLabel tone="warn">{`Compare: ${row.look_text ?? 'not sure'}`}</StatusLabel>;
  }
}

/** Likeness is cut, not rounded, so that only equal texts get a 1. */
export function likeness(value: number): string {
  return formatNumber(Math.floor(value * 100) / 100, { minimumFractionDigits: 2 });
}

/** How a document is like the one that stays. */
export function likeText(row: Copy): string {
  if (row.state === 'keep') return '';
  if (row.same_text) return 'Same text';
  const parts = [
    ...(row.overlap === null ? [] : [`${likeness(row.overlap)} of the word groups`]),
    ...(row.meaning === null ? [] : [`${likeness(row.meaning)} in meaning`]),
  ];
  return parts.join(', ') || 'Not measured';
}

export function loadOverview(projectId: string, signal: AbortSignal): Promise<Overview> {
  return unwrap(
    engine.GET('/api/v1/curation/duplicates', {
      params: { query: { project_id: projectId } },
      signal,
    }),
  );
}
