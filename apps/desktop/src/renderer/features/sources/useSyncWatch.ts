import type { Schemas } from '@nexgile/api-client';
import { useEffect, useState } from 'react';

type Source = Schemas['SourceInfo'];

const EVERY_MS = 1000;
/** A report appears a moment after the start. After this time the app stops looking for it. */
const APPEARS_WITHIN_MS = 30_000;

/** Documents that are stored and wait to be read. */
export function unread(source: Source): number {
  return source.documents_by_state['stored'] ?? 0;
}

/** Loads again each second while a sync runs or documents are read. Call `expect` after you started one. */
export function useSyncWatch(sources: readonly Source[], reload: () => void) {
  const [expected, setExpected] = useState<
    Record<string, { before: string | null; until: number }>
  >({});

  function isRunning(source: Source): boolean {
    if (source.last_sync?.state === 'running') return true;
    const wait = expected[source.id];
    return (
      wait !== undefined &&
      wait.before === (source.last_sync?.id ?? null) &&
      Date.now() < wait.until
    );
  }

  const busy = sources.some((source) => isRunning(source) || unread(source) > 0);
  useEffect(() => {
    if (!busy) return undefined;
    const timer = setInterval(reload, EVERY_MS);
    return () => clearInterval(timer);
  }, [busy, reload]);

  return {
    isRunning,
    expect(sourceId: string) {
      const before = sources.find((source) => source.id === sourceId)?.last_sync?.id ?? null;
      setExpected((old) => ({
        ...old,
        [sourceId]: { before, until: Date.now() + APPEARS_WITHIN_MS },
      }));
      reload();
    },
  };
}
