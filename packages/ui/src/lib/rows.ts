import { useCallback, useEffect, useMemo, useRef, useState } from 'react';

import { toProblem, type Problem } from './problem';

/**
 * Rows that a table asks for when they become visible. `at` returns undefined
 * for a row that is not there yet, and the table then shows a placeholder.
 */
export interface RowSource<Row> {
  /** How many rows the table can scroll through now. */
  count: number;
  /** How many there are in all, when that is known. */
  total: number | null;
  at: (index: number) => Row | undefined;
  /** The table calls this when other rows become visible. */
  onVisible: (first: number, last: number) => void;
  /** The first rows are not there yet. */
  loading: boolean;
  problem: Problem | null;
  /** After a problem it goes on where it stopped. Without one, it asks for the list as it is now,
   * and the old rows stay until the new ones are there. */
  reload: () => void;
}

export interface Page<Row> {
  items: readonly Row[];
  /** The engine's `next_cursor`. Null on the last page. */
  nextCursor: string | null;
  total?: number | null;
}

/**
 * For the engine's lists, which hand out a cursor for the next page. More rows
 * are loaded when the user comes near the end.
 */
export function useCursorRows<Row>(
  fetchPage: (request: {
    cursor: string | null;
    limit: number;
    signal: AbortSignal;
  }) => Promise<Page<Row>>,
  deps: readonly unknown[],
  limit = 200,
): RowSource<Row> {
  interface State {
    items: readonly Row[];
    cursor: string | null;
    done: boolean;
    total: number | null;
    problem: Problem | null;
  }
  const start: State = { items: [], cursor: null, done: false, total: null, problem: null };
  const [state, setState] = useState<State>(start);
  const stateRef = useRef(state);
  stateRef.current = state;
  const fetchRef = useRef(fetchPage);
  fetchRef.current = fetchPage;
  const active = useRef<AbortController | null>(null);
  /** The rows on the screen are from before a change. */
  const old = useRef(false);

  /** One more page, or with `again` the list from its start, with at least that many rows. */
  const next = useCallback(
    (again?: number) => {
      const fresh = again !== undefined;
      if (active.current && !fresh) return;
      active.current?.abort();
      const controller = new AbortController();
      active.current = controller;
      const { signal } = controller;
      const load = async () => {
        let items = fresh ? [] : stateRef.current.items;
        let cursor = fresh ? null : stateRef.current.cursor;
        let page: Page<Row>;
        do {
          page = await fetchRef.current({ cursor, limit, signal });
          items = [...items, ...page.items];
          cursor = page.nextCursor;
          // A search in a very large list can answer with a cursor and no rows: none so far.
        } while (
          cursor !== null &&
          !signal.aborted &&
          (page.items.length === 0 || (fresh && items.length < again))
        );
        return { items, cursor, total: page.total };
      };
      load().then(
        ({ items, cursor, total }) => {
          if (signal.aborted) return;
          active.current = null;
          old.current = false;
          setState({
            items,
            cursor,
            done: cursor === null,
            total: total ?? (cursor === null ? items.length : null),
            problem: null,
          });
        },
        (error: unknown) => {
          if (signal.aborted) return;
          active.current = null;
          setState((now) => ({ ...now, problem: toProblem(error) }));
        },
      );
    },
    [limit],
  );

  useEffect(() => {
    setState(start);
    next(0);
    return () => {
      active.current?.abort();
      active.current = null;
    };
  }, deps);

  const { items, done, total, problem } = state;
  const at = useCallback((index: number) => items[index], [items]);
  const onVisible = useCallback(
    (_first: number, last: number) => {
      const now = stateRef.current;
      if (!now.done && !now.problem && last >= now.items.length - Math.floor(limit / 2)) next();
    },
    [limit, next],
  );
  const reload = useCallback(() => {
    const { items: shown, problem: failed } = stateRef.current;
    if (!failed) old.current = true;
    setState((now) => ({ ...now, problem: null }));
    if (old.current || shown.length === 0) next(shown.length);
    else next();
  }, [next]);

  return useMemo(
    () => ({
      // One placeholder at the end shows that there is more.
      count: items.length + (done || items.length === 0 ? 0 : 1),
      total,
      at,
      onVisible,
      loading: items.length === 0 && !done && !problem,
      problem,
      reload,
    }),
    [items, done, total, at, onVisible, problem, reload],
  );
}

/**
 * For lists where any part can be asked for by its position. Only the pages
 * that the user looks at are loaded, also after a jump to the end.
 */
export function useIndexedRows<Row>(
  count: number,
  fetchRange: (request: {
    start: number;
    limit: number;
    signal: AbortSignal;
  }) => Promise<readonly Row[]>,
  deps: readonly unknown[],
  limit = 200,
): RowSource<Row> {
  const pages = useRef(new Map<number, readonly Row[]>());
  const pending = useRef(new Map<number, AbortController>());
  /** Pages from before a change. They stay on the screen until they have come again. */
  const old = useRef(new Set<number>());
  const [version, setVersion] = useState(0);
  const [problem, setProblem] = useState<Problem | null>(null);
  const fetchRef = useRef(fetchRange);
  fetchRef.current = fetchRange;
  const visible = useRef<[number, number]>([0, 0]);

  const ask = useCallback(
    (page: number) => {
      if (pending.current.has(page)) return;
      if (pages.current.has(page) && !old.current.has(page)) return;
      const controller = new AbortController();
      pending.current.set(page, controller);
      fetchRef.current({ start: page * limit, limit, signal: controller.signal }).then(
        (items) => {
          if (controller.signal.aborted) return;
          pending.current.delete(page);
          pages.current.set(page, items);
          old.current.delete(page);
          setVersion((v) => v + 1);
        },
        (error: unknown) => {
          if (controller.signal.aborted) return;
          pending.current.delete(page);
          setProblem(toProblem(error));
        },
      );
    },
    [limit],
  );

  const onVisible = useCallback(
    (first: number, last: number) => {
      visible.current = [first, last];
      if (count === 0) return;
      const from = Math.floor(first / limit);
      const to = Math.floor(Math.min(last, count - 1) / limit);
      // Someone who drags the scroll bar passes many pages. Forget those.
      for (const [page, controller] of pending.current) {
        if (page < from || page > to) {
          controller.abort();
          pending.current.delete(page);
        }
      }
      for (let page = from; page <= to; page += 1) ask(page);
    },
    [ask, count, limit],
  );

  const reset = useCallback(() => {
    for (const controller of pending.current.values()) controller.abort();
    pending.current.clear();
    pages.current.clear();
    old.current.clear();
    setProblem(null);
    setVersion((v) => v + 1);
  }, []);

  const started = useRef(false);
  useEffect(() => {
    // The table has asked for its first rows already. Only a change starts again.
    if (started.current) reset();
    started.current = true;
    onVisible(visible.current[0], visible.current[1]);
    return () => {
      for (const controller of pending.current.values()) controller.abort();
      pending.current.clear();
    };
  }, [count, ...deps]);

  const reload = useCallback(() => {
    if (!problem) {
      for (const controller of pending.current.values()) controller.abort();
      pending.current.clear();
      old.current = new Set(pages.current.keys());
    }
    setProblem(null);
    onVisible(visible.current[0], visible.current[1]);
  }, [onVisible, problem]);

  return useMemo(
    () => ({
      count,
      total: count,
      at: (index: number) => pages.current.get(Math.floor(index / limit))?.[index % limit],
      onVisible,
      loading: false,
      problem,
      reload,
    }),
    // `version` changes when a page arrives.
    [count, limit, onVisible, problem, reload, version],
  );
}
