/** What more than one screen of this module needs from the engine. */
import { type Schemas, unwrap } from '@nexgile/api-client';
import { type Page, type Problem, toProblem } from '@nexgile/ui';
import { useCallback, useEffect, useRef, useState } from 'react';
import { engine } from '../../app/engine';

export type Run = Schemas['CurationRun'];

/** The engine writes `next_cursor`, and the tables read `nextCursor`. */
export async function asPage<Row>(
  answer: Promise<{ items: Row[]; next_cursor?: string | null }>,
): Promise<Page<Row>> {
  const { items, next_cursor } = await answer;
  return { items, nextCursor: next_cursor ?? null };
}

const POLL_MS = 1000;

/**
 * Follows a piece of slow work until it ends, then calls `onEnd` once. The engine will
 * send events later (#28). Until then this asks once a second while something runs.
 */
export function useRun(known: Run | null | undefined, onEnd: () => void) {
  const [run, setRun] = useState<Run | null>(known ?? null);
  const [problem, setProblem] = useState<Problem | null>(null);
  const end = useRef(onEnd);
  end.current = onEnd;

  useEffect(() => setRun(known ?? null), [known]);

  const running = run?.state === 'running' ? run.id : null;
  useEffect(() => {
    if (running === null) return undefined;
    const controller = new AbortController();
    let timer = 0;
    const ask = async () => {
      try {
        const now = await unwrap(
          engine.GET('/api/v1/curation/runs/{run_id}', {
            params: { path: { run_id: running } },
            signal: controller.signal,
          }),
        );
        if (controller.signal.aborted) return;
        setRun(now);
        setProblem(null);
        if (now.state !== 'running') {
          end.current();
          return;
        }
      } catch (error) {
        if (controller.signal.aborted) return;
        setProblem(toProblem(error));
      }
      timer = window.setTimeout(ask, POLL_MS);
    };
    timer = window.setTimeout(ask, POLL_MS);
    return () => {
      controller.abort();
      window.clearTimeout(timer);
    };
  }, [running]);

  const start = useCallback(async (begin: () => Promise<Run>) => {
    setProblem(null);
    try {
      setRun(await begin());
    } catch (error) {
      setProblem(toProblem(error));
    }
  }, []);

  const stop = useCallback(async () => {
    if (running === null) return;
    try {
      await unwrap(
        engine.POST('/api/v1/curation/runs/{run_id}/cancel', {
          params: { path: { run_id: running } },
        }),
      );
    } catch (error) {
      setProblem(toProblem(error));
    }
  }, [running]);

  return { run, problem, start, stop };
}
