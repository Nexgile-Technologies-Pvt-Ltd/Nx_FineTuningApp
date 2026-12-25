/** All projects, for the switcher at the top. */
import { unwrap } from '@nexgile/api-client';
import { type Loadable, useRequest } from '@nexgile/ui';
import { engine } from './engine';
import { useLiveReload } from './live';
import type { ProjectChoice } from './projects';

export async function loadProjects(signal: AbortSignal): Promise<readonly ProjectChoice[]> {
  const found: ProjectChoice[] = [];
  let cursor: string | null = null;
  do {
    const page: Awaited<ReturnType<typeof onePage>> = await onePage(cursor, signal);
    for (const one of page.items) {
      found.push({
        id: one.id,
        name: one.name,
        businessUnit: one.business_unit,
        archived: one.archived_at !== null,
        sample: one.is_sample,
      });
    }
    cursor = page.next_cursor ?? null;
  } while (cursor);
  const byName = new Intl.Collator(undefined, { numeric: true, sensitivity: 'base' });
  return found.sort((a, b) => byName.compare(a.name, b.name));
}

function onePage(cursor: string | null, signal: AbortSignal) {
  return unwrap(
    engine.GET('/api/v1/projects', {
      params: { query: { archived: true, limit: 200, ...(cursor ? { cursor } : {}) } },
      signal,
    }),
  );
}

/** Null when the `projects` module is off. */
export function useProjectList(isOn: boolean): Loadable<readonly ProjectChoice[]> | null {
  const list = useRequest(
    (signal) => (isOn ? loadProjects(signal) : Promise.resolve([] as const)),
    [isOn],
  );
  useLiveReload(isOn ? ['projects.changed'] : [], list.reload);
  return isOn ? list : null;
}
