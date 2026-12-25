/** What more than one screen of this module needs from the engine. */
import { type Schemas, unwrap } from '@nexgile/api-client';
import { type Page, type Problem, toProblem } from '@nexgile/ui';
import { useCallback, useEffect, useRef, useState } from 'react';
import { engine } from '../../app/engine';
import { listen, MISSED } from '../../app/live';

export type Run = Schemas['CurationRun'];

/** The engine writes `next_cursor`, and the tables read `nextCursor`. */
export async function asPage<Row>(
  answer: Promise<{ items: Row[]; next_cursor?: string | null }>,
): Promise<Page<Row>> {
  const { items, next_cursor } = await answer;
  return { items, nextCursor: next_cursor ?? null };
}

/** Not over yet: it works, waits for its turn, or is paused. */
export function isActive(run: Run | null): run is Run {
  return run !== null && ['queued', 'running', 'paused'].includes(run.state);
}

/** An answer that was on its way when somebody started new work does not know that work yet. */
function laterOf(shown: Run | null, known: Run | null): Run | null {
  if (shown === null || known === null) return known ?? shown;
  if (shown.id === known.id) return known;
  return Date.parse(shown.created_at) > Date.parse(known.created_at) ? shown : known;
}

/** Follows a piece of slow work through the events of its job, and calls `onEnd` when it ends. */
export function useRun(known: Run | null | undefined, onEnd: () => void) {
  const [run, setRun] = useState<Run | null>(known ?? null);
  const [problem, setProblem] = useState<Problem | null>(null);
  const end = useRef(onEnd);
  end.current = onEnd;

  useEffect(() => setRun((shown) => laterOf(shown, known ?? null)), [known]);

  const id = run?.id ?? null;
  const active = isActive(run);
  const wasActive = useRef(active);
  useEffect(() => {
    if (wasActive.current && !active) end.current();
    wasActive.current = active;
  }, [active]);

  useEffect(() => {
    if (id === null) return undefined;
    const controller = new AbortController();
    let asking = false;
    let again = false;
    const ask = async () => {
      if (asking) {
        again = true;
        return;
      }
      asking = true;
      try {
        const now = await unwrap(
          engine.GET('/api/v1/curation/runs/{run_id}', {
            params: { path: { run_id: id } },
            signal: controller.signal,
          }),
        );
        if (controller.signal.aborted) return;
        setRun(now);
        setProblem(null);
      } catch (error) {
        if (!controller.signal.aborted) setProblem(toProblem(error));
      } finally {
        asking = false;
        if (again && !controller.signal.aborted) {
          again = false;
          void ask();
        }
      }
    };
    const stopListening = listen(['jobs'], ({ topic, data }) => {
      if (topic === MISSED || data.id === id) void ask();
    });
    // It may have ended before this screen began to listen.
    if (active) void ask();
    return () => {
      controller.abort();
      stopListening();
    };
  }, [id, active]);

  const start = useCallback(async (begin: () => Promise<Run>) => {
    setProblem(null);
    try {
      setRun(await begin());
    } catch (error) {
      setProblem(toProblem(error));
    }
  }, []);

  const tell = useCallback(
    async (what: 'cancel' | 'resume') => {
      if (id === null) return;
      const job = { params: { path: { job_id: id } } };
      try {
        await unwrap(
          what === 'cancel'
            ? engine.POST('/api/v1/core/jobs/{job_id}/cancel', job)
            : engine.POST('/api/v1/core/jobs/{job_id}/resume', job),
        );
      } catch (error) {
        setProblem(toProblem(error));
      }
    },
    [id],
  );

  return { run, active, problem, start, tell };
}
