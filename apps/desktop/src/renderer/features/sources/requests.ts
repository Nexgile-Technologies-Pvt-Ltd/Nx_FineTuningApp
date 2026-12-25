/** The calls to `/api/v1/sources` that more than one screen makes. */
import { type Schemas, unwrap } from '@nexgile/api-client';
import type { Page } from '@nexgile/ui';
import { engine } from '../../app/engine';

/** The engine writes `next_cursor`, and the tables read `nextCursor`. */
export async function asPage<Row>(
  answer: Promise<{ items: Row[]; next_cursor?: string | null }>,
): Promise<Page<Row>> {
  const { items, next_cursor } = await answer;
  return { items, nextCursor: next_cursor ?? null };
}

export function loadSources(projectId: string, signal: AbortSignal) {
  return unwrap(
    engine.GET('/api/v1/sources/connections', {
      params: { query: { project_id: projectId, limit: 200 } },
      signal,
    }),
  );
}

/** `acceptGone` says that so many missing files were really deleted. */
export function startSync(sourceId: string, acceptGone = 0) {
  return unwrap(
    engine.POST('/api/v1/sources/connections/{source_id}/syncs', {
      params: { path: { source_id: sourceId } },
      body: { accept_gone: acceptGone },
    }),
  );
}

export function changeSource(sourceId: string, change: Partial<Schemas['SourceChange']>) {
  return unwrap(
    engine.PATCH('/api/v1/sources/connections/{source_id}', {
      params: { path: { source_id: sourceId } },
      body: { session_only: false, allow_addresses: false, ...change },
    }),
  );
}
