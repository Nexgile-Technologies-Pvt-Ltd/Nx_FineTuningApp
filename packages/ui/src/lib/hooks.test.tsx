import { act, renderHook, waitFor } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';

import { useForm } from '../components/Form';
import { useCursorRows, useIndexedRows } from './rows';
import { useRequest } from './useRequest';

function later<T>() {
  let resolve!: (value: T) => void;
  let reject!: (error: unknown) => void;
  const promise = new Promise<T>((yes, no) => {
    resolve = yes;
    reject = no;
  });
  return { promise, resolve, reject };
}

describe('useRequest', () => {
  it('throws away an answer that comes after a newer question', async () => {
    const answers = { a: later<string>(), b: later<string>() };
    const { result, rerender } = renderHook(
      ({ id }: { id: 'a' | 'b' }) => useRequest(() => answers[id].promise, [id]),
      { initialProps: { id: 'a' } as { id: 'a' | 'b' } },
    );
    rerender({ id: 'b' });
    await act(async () => answers.b.resolve('new'));
    await act(async () => answers.a.resolve('old'));
    expect(result.current).toMatchObject({ status: 'ready', data: 'new' });
  });

  it('asks again when something changed before the first answer came', async () => {
    const [early, late] = [later<string>(), later<string>()];
    const load = vi.fn(() => late.promise).mockReturnValueOnce(early.promise);
    const { result } = renderHook(() => useRequest(load, []));
    act(() => result.current.reload());
    await act(async () => early.resolve('before the change'));
    expect(result.current.status).toBe('loading');
    await act(async () => late.resolve('after the change'));
    expect(result.current).toMatchObject({ status: 'ready', data: 'after the change' });
  });

  it('keeps the old data when a refresh fails, and says so', async () => {
    let fail = false;
    const { result } = renderHook(() =>
      useRequest(async () => {
        if (fail) throw new Error('The engine does not answer.');
        return 'data';
      }, []),
    );
    await waitFor(() => expect(result.current.status).toBe('ready'));
    fail = true;
    await act(async () => {
      if (result.current.status === 'ready') result.current.reload();
    });
    expect(result.current).toMatchObject({
      status: 'ready',
      data: 'data',
      refreshing: false,
      problem: { detail: 'The engine does not answer.' },
    });
  });

  it('aborts the request when the screen is left', () => {
    let signal: AbortSignal | undefined;
    const { unmount } = renderHook(() =>
      useRequest((given) => {
        signal = given;
        return new Promise(() => undefined);
      }, []),
    );
    unmount();
    expect(signal?.aborted).toBe(true);
  });
});

describe('useCursorRows', () => {
  it('loads the next page only near the end, and once', async () => {
    const fetchPage = vi.fn(async ({ cursor }: { cursor: string | null }) => {
      const start = Number(cursor ?? 0);
      return {
        items: Array.from({ length: 10 }, (_, i) => start + i),
        nextCursor: start + 10 < 30 ? String(start + 10) : null,
      };
    });
    const { result } = renderHook(() => useCursorRows(fetchPage, [], 10));
    await waitFor(() => expect(result.current.count).toBe(11));
    expect(result.current.total).toBeNull();
    act(() => result.current.onVisible(0, 3));
    expect(fetchPage).toHaveBeenCalledTimes(1);
    act(() => {
      result.current.onVisible(2, 9);
      result.current.onVisible(3, 10);
    });
    await waitFor(() => expect(result.current.count).toBe(21));
    expect(fetchPage).toHaveBeenCalledTimes(2);
    act(() => result.current.onVisible(10, 20));
    await waitFor(() => expect(result.current.total).toBe(30));
    expect(result.current.count).toBe(30);
    expect(result.current.at(29)).toBe(29);
  });

  it('goes on by itself when a page has no rows but a cursor', async () => {
    const pages: Record<string, { items: string[]; nextCursor: string | null }> = {
      start: { items: [], nextCursor: 'a' },
      a: { items: [], nextCursor: 'b' },
      b: { items: ['found'], nextCursor: 'c' },
      c: { items: [], nextCursor: 'd' },
      d: { items: [], nextCursor: null },
    };
    const fetchPage = vi.fn(async ({ cursor }: { cursor: string | null }) => {
      const page = pages[cursor ?? 'start'];
      if (!page) throw new Error('No such page.');
      return page;
    });
    const { result } = renderHook(() => useCursorRows(fetchPage, [], 10));
    expect(result.current.loading).toBe(true);
    await waitFor(() => expect(result.current.at(0)).toBe('found'));
    expect(fetchPage).toHaveBeenCalledTimes(3);
    act(() => result.current.onVisible(0, 1));
    await waitFor(() => expect(result.current.total).toBe(1));
    expect(fetchPage).toHaveBeenCalledTimes(5);
  });

  it('keeps the rows when the next page fails, and goes on after a new try', async () => {
    let broken = true;
    const { result } = renderHook(() =>
      useCursorRows(
        async ({ cursor }) => {
          if (cursor && broken) throw new Error('Lost.');
          return { items: [cursor ?? 'first'], nextCursor: cursor ? null : 'second' };
        },
        [],
        1,
      ),
    );
    await waitFor(() => expect(result.current.count).toBe(2));
    act(() => result.current.onVisible(0, 1));
    await waitFor(() => expect(result.current.problem?.detail).toBe('Lost.'));
    expect(result.current.at(0)).toBe('first');
    broken = false;
    act(() => result.current.reload());
    await waitFor(() => expect(result.current.at(1)).toBe('second'));
    expect(result.current.problem).toBeNull();
  });

  it('shows the list as it is now after a change, with as many rows as before', async () => {
    let all = Array.from({ length: 25 }, (_, i) => `row ${i}`);
    const { result } = renderHook(() =>
      useCursorRows(
        async ({ cursor, limit }) => {
          const start = Number(cursor ?? 0);
          const end = start + limit;
          return { items: all.slice(start, end), nextCursor: end < all.length ? `${end}` : null };
        },
        [],
        10,
      ),
    );
    await waitFor(() => expect(result.current.count).toBe(11));
    act(() => result.current.onVisible(0, 10));
    await waitFor(() => expect(result.current.at(19)).toBe('row 19'));
    all = all.filter((row) => row !== 'row 3');
    act(() => result.current.reload());
    // the old rows stay until the new ones are there
    expect(result.current.at(3)).toBe('row 3');
    await waitFor(() => expect(result.current.at(3)).toBe('row 4'));
    expect(result.current.at(19)).toBe('row 20');
    act(() => result.current.onVisible(10, 20));
    await waitFor(() => expect(result.current.total).toBe(24));
    // after the last page there is no cursor, and the first page must not come once more
    all = all.filter((row) => row !== 'row 0');
    act(() => result.current.reload());
    await waitFor(() => expect(result.current.total).toBe(23));
    const rows = Array.from({ length: result.current.count }, (_, i) => result.current.at(i));
    expect(rows).toEqual(all);
  });
});

describe('useIndexedRows', () => {
  it('asks only for the pages that are visible', async () => {
    const asked: number[] = [];
    const { result } = renderHook(() =>
      useIndexedRows(
        100_000,
        async ({ start, limit }) => {
          asked.push(start);
          return Array.from({ length: limit }, (_, i) => start + i);
        },
        [],
        100,
      ),
    );
    act(() => result.current.onVisible(99_950, 99_999));
    await waitFor(() => expect(result.current.at(99_999)).toBe(99_999));
    expect(result.current.at(50_000)).toBeUndefined();
    expect(new Set(asked)).toEqual(new Set([0, 99_900]));
  });

  it('asks again for what it had after a change, and keeps the old rows until then', async () => {
    let state = 'old';
    const { result } = renderHook(() =>
      useIndexedRows(
        30,
        async ({ start, limit }) =>
          Array.from({ length: limit }, (_, i) => `${state} ${start + i}`),
        [],
        10,
      ),
    );
    act(() => result.current.onVisible(0, 19));
    await waitFor(() => expect(result.current.at(19)).toBe('old 19'));
    act(() => result.current.onVisible(0, 9));
    state = 'new';
    act(() => result.current.reload());
    expect(result.current.at(0)).toBe('old 0');
    await waitFor(() => expect(result.current.at(0)).toBe('new 0'));
    act(() => result.current.onVisible(10, 19));
    await waitFor(() => expect(result.current.at(10)).toBe('new 10'));
  });
});

describe('useForm', () => {
  it('does not save twice when it is sent twice', async () => {
    const answer = later<void>();
    const save = vi.fn(() => answer.promise);
    const { result } = renderHook(() => useForm({ initial: { name: 'a' }, onSubmit: save }));
    await act(async () => {
      void result.current.submit();
      void result.current.submit();
      answer.resolve();
    });
    expect(save).toHaveBeenCalledTimes(1);
  });

  it('is dirty only while something differs from what was saved', async () => {
    const { result } = renderHook(() =>
      useForm({ initial: { name: 'a' }, onSubmit: () => undefined }),
    );
    act(() => result.current.set('name', 'b'));
    expect(result.current.dirty).toBe(true);
    act(() => result.current.set('name', 'a'));
    expect(result.current.dirty).toBe(false);
    act(() => result.current.set('name', 'c'));
    await act(async () => void (await result.current.submit()));
    expect(result.current.dirty).toBe(false);
  });

  it('shows messages for unknown fields above the buttons', async () => {
    const { result } = renderHook(() =>
      useForm({
        initial: { name: 'a' },
        onSubmit: () => {
          throw {
            code: 'x.refused',
            detail: 'Not saved.',
            next_step: 'Change it.',
            errors: { name: 'Taken.', hidden: 'The budget is used up.' },
          };
        },
      }),
    );
    await act(async () => void (await result.current.submit()));
    expect(result.current.errors.name).toBe('Taken.');
    expect(result.current.problem?.detail).toBe('Not saved. The budget is used up.');
  });
});
