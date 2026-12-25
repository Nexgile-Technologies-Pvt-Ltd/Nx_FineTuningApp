import { unwrap } from '@nexgile/api-client';
import { plural } from '@nexgile/ui';
import { engine } from '../../app/engine';
import { defineFeature, type SearchHit } from '../../app/feature';
import type { Version } from './api';
import { CompareScreen } from './CompareScreen';
import { DatasetsScreen } from './DatasetsScreen';
import { ReviewScreen } from './ReviewScreen';
import { SharedReviewScreen } from './SharedReviewScreen';
import { VersionScreen } from './VersionScreen';

const MOST_HITS = 10;

/** The newest version of each dataset with this text in its name. The list is newest first. */
async function search(
  query: string,
  { projectId, signal }: { projectId: string | null; signal: AbortSignal },
): Promise<readonly SearchHit[]> {
  if (!projectId) return [];
  const wanted = query.toLowerCase();
  const hits = new Map<string, SearchHit>();
  let cursor: string | null | undefined = null;
  do {
    const found: { items: Version[]; next_cursor?: string | null } = await unwrap(
      engine.GET('/api/v1/datasets/versions', {
        params: { query: { project_id: projectId, limit: 200, cursor } },
        signal,
      }),
    );
    for (const one of found.items) {
      if (hits.has(one.dataset_id) || !one.dataset_name.toLowerCase().includes(wanted)) continue;
      hits.set(one.dataset_id, {
        kind: 'Dataset',
        label: one.dataset_name,
        note: `Version ${one.number}, ${plural(one.row_count, 'row', 'rows')}`,
        path: `/datasets/versions/${one.id}`,
      });
    }
    cursor = found.next_cursor;
  } while (cursor && hits.size < MOST_HITS);
  return [...hits.values()].slice(0, MOST_HITS);
}

export default defineFeature({
  module: 'datasets',
  menu: [{ label: 'Datasets', icon: 'table', path: '/datasets', group: 'data', order: 40 }],
  routes: [
    { path: '/datasets', title: 'Datasets', screen: DatasetsScreen },
    { path: '/datasets/compare', title: 'Compare dataset versions', screen: CompareScreen },
    { path: '/datasets/versions/:id', title: 'Dataset version', screen: VersionScreen },
    { path: '/datasets/versions/:id/review', title: 'Review', screen: ReviewScreen },
    {
      path: '/datasets/versions/:id/shared-review',
      title: 'Your rows',
      screen: SharedReviewScreen,
    },
  ],
  search,
});
