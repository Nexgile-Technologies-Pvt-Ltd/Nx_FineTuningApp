import type { Schemas } from '@nexgile/api-client';
import { useEffect } from 'react';

type Source = Schemas['SourceInfo'];

const EVERY_MS = 1000;

/** Documents that are stored and wait to be read. */
export function unread(source: Source): number {
  return source.documents_by_state['stored'] ?? 0;
}

/** A sync that waits for its turn or runs. A paused one stays as it is. */
export function isSyncing(source: Source): boolean {
  return source.sync_now === 'queued' || source.sync_now === 'running';
}

/** Loads again each second while a sync runs or documents are read. */
export function useSyncWatch(sources: readonly Source[], reload: () => void) {
  const busy = sources.some((source) => isSyncing(source) || unread(source) > 0);
  useEffect(() => {
    if (!busy) return undefined;
    const timer = setInterval(reload, EVERY_MS);
    return () => clearInterval(timer);
  }, [busy, reload]);
}
