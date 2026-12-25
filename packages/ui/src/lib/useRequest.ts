import { useCallback, useEffect, useRef, useState } from 'react';

import { toProblem, type Problem } from './problem';

/**
 * The state of one request. `Load` draws each of them, so that a screen that
 * waits 30 seconds, fails or finds nothing always says so.
 */
export type Loadable<T> =
  | { status: 'loading'; since: number; cancel: () => void; reload: () => void }
  | { status: 'stopped'; reload: () => void }
  | { status: 'error'; problem: Problem; reload: () => void }
  | {
      status: 'ready';
      data: T;
      /** When this data arrived, from `Date.now()`. */
      at: number;
      refreshing: boolean;
      /** The last attempt to refresh failed. `data` is still the older data. */
      problem: Problem | null;
      reload: () => void;
    };

type Inner<T> =
  | { status: 'loading'; since: number }
  | { status: 'stopped' }
  | { status: 'error'; problem: Problem }
  | { status: 'ready'; data: T; at: number; refreshing: boolean; problem: Problem | null };

/**
 * Runs `load` now and each time `deps` change. An answer that arrives after a
 * newer request has started is thrown away. `load` gets a signal that is
 * aborted when the answer is no longer needed: pass it on.
 *
 * Call `reload` after you have changed something, also when the first answer is
 * still on its way. That answer may be older than your change.
 */
export function useRequest<T>(
  load: (signal: AbortSignal) => Promise<T>,
  deps: readonly unknown[],
): Loadable<T> {
  const [state, setState] = useState<Inner<T>>(() => ({ status: 'loading', since: Date.now() }));
  const loadRef = useRef(load);
  loadRef.current = load;
  const current = useRef<AbortController | null>(null);

  const run = useCallback((keepOld: boolean) => {
    current.current?.abort();
    const controller = new AbortController();
    current.current = controller;
    setState((old) =>
      keepOld && old.status === 'ready'
        ? { ...old, refreshing: true }
        : { status: 'loading', since: Date.now() },
    );
    loadRef.current(controller.signal).then(
      (data) => {
        if (controller.signal.aborted) return;
        setState({ status: 'ready', data, at: Date.now(), refreshing: false, problem: null });
      },
      (error: unknown) => {
        if (controller.signal.aborted) return;
        const problem = toProblem(error);
        setState((old) =>
          keepOld && old.status === 'ready'
            ? { ...old, refreshing: false, problem }
            : { status: 'error', problem },
        );
      },
    );
  }, []);

  useEffect(() => {
    run(false);
    return () => current.current?.abort();
    // The caller decides when to load again.
  }, deps);

  const reload = useCallback(() => run(true), [run]);
  const cancel = useCallback(() => {
    current.current?.abort();
    setState({ status: 'stopped' });
  }, []);

  if (state.status === 'loading') return { ...state, cancel, reload };
  return { ...state, reload };
}
