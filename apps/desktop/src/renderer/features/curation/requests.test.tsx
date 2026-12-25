import { act, cleanup, renderHook } from '@testing-library/react';
import { afterEach, describe, expect, it } from 'vitest';
import { type Run, useRun } from './requests';
import { API, AT, ID, PROJECT, playEngine } from './testing';

/** Everything in this file is made up. */
afterEach(() => {
  cleanup();
  window.nx = undefined;
});

const LATER_ID = '01900000-0000-7000-8000-000000000002';

const earlier: Run = {
  id: ID,
  project_id: PROJECT,
  kind: 'privacy',
  state: 'succeeded',
  done: 20,
  total: 20,
  result: {},
  error: null,
  error_next_step: null,
  created_at: AT,
  finished_at: AT,
};
const later: Run = {
  ...earlier,
  id: LATER_ID,
  state: 'running',
  done: 5,
  created_at: '2026-12-25T09:00:00.500Z',
  finished_at: null,
};

describe('slow work that a person starts', () => {
  it.each([
    ['no work', null],
    ['the work before', { ...earlier }],
  ])('stays on the screen when an older answer still names %s', async (_, old) => {
    playEngine({ [`GET ${API}/runs/${LATER_ID}`]: later, [`GET ${API}/runs/${ID}`]: earlier });
    const { result, rerender } = renderHook(({ known }) => useRun(known, () => undefined), {
      initialProps: { known: earlier as Run | null },
    });
    await act(() => result.current.start(async () => later));
    rerender({ known: old });
    expect(result.current.run?.id).toBe(LATER_ID);
    expect(result.current.active).toBe(true);
  });

  it('gives way to work that somebody else started after it', () => {
    playEngine({ [`GET ${API}/runs/${LATER_ID}`]: later });
    const { result, rerender } = renderHook(({ known }) => useRun(known, () => undefined), {
      initialProps: { known: earlier },
    });
    rerender({ known: later });
    expect(result.current.run?.id).toBe(LATER_ID);
  });
});
