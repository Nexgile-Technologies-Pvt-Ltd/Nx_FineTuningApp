/** One run, read again while it works. */
import { unwrap } from '@nexgile/api-client';
import { type Loadable, useRequest } from '@nexgile/ui';
import { useEffect } from 'react';
import { engine } from '../../app/engine';
import { isWorking, type RunReport } from './run-words';

/** How often to look while a run works. */
export const FOLLOW_MS = 2_000;

export function useRun(id: string): Loadable<RunReport> {
  const run = useRequest(
    (signal) =>
      unwrap(
        engine.GET('/api/v1/evaluation/runs/{run_id}', {
          params: { path: { run_id: id } },
          signal,
        }),
      ),
    [id],
  );
  const reload = run.status === 'ready' ? run.reload : null;
  useFollow(run.status === 'ready' && !run.refreshing && isWorking(run.data.run), reload);
  return run;
}

/**
 * Calls `reload` again and again for as long as `on` is true. Turn it off while a request is
 * under way, because a new request ends the one before.
 */
export function useFollow(on: boolean, reload: (() => void) | null) {
  useEffect(() => {
    if (!on || !reload) return;
    const timer = setInterval(() => {
      // A window that nobody sees does not need fresh numbers.
      if (!document.hidden) reload();
    }, FOLLOW_MS);
    return () => clearInterval(timer);
  }, [on, reload]);
}
