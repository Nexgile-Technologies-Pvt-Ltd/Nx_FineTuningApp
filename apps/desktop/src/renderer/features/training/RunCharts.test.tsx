/** The charts of a run and of a launch on the screen. The runs are recorded or made up. */
import { cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { MemoryRouter } from 'react-router';
import { afterEach, beforeAll, expect, it, vi } from 'vitest';
import GPU from '../../../../../../fixtures/charts/run-gpu.json';
import PAUSED from '../../../../../../fixtures/charts/run-paused.json';
import type { Bridge } from '../../../shared/bridge';
import { type Event, type Run, stagesOf } from './data';
import { LaunchCharts } from './LaunchCharts';
import { RunCharts } from './RunCharts';

const gpu = GPU.events as unknown as Event[];
const paused = PAUSED.events as unknown as Event[];

const run = (values: object = {}) =>
  ({
    id: '01900000-0000-7000-8000-0000000000a1',
    name: 'Sample run',
    model_id: 'sample-7b',
    model_name: 'Sample 7B',
    dataset_names: ['Sample claims, version 3'],
    state: 'succeeded',
    ended_at: '2026-12-25T10:52:00Z',
    sample: true,
    ...values,
  }) as unknown as Run;

const EUROS = { price_per_hour_micros: '2160000', price_currency: 'EUR' };

beforeAll(() => {
  globalThis.ResizeObserver ??= class {
    observe() {}
    unobserve() {}
    disconnect() {}
  };
});

afterEach(() => {
  cleanup();
  vi.useRealTimers();
  window.nx = undefined;
});

const show = (of: Run, events: readonly Event[]) =>
  render(
    <MemoryRouter>
      <RunCharts run={of} events={events} stages={stagesOf(events)} />
    </MemoryRouter>,
  );

it('shows all charts of a run with a GPU and a price', () => {
  show(run(EUROS), gpu);
  for (const words of [
    /^The validation loss was lowest at step 42/,
    /^The gradients are steady/,
    /^The learning rate has fallen/,
    /^The run needs 17 GB of 24 GB$/,
    /^The GPU is busy 93% of the time$/,
    /^The run took 6 min 17 s of work$/,
    /^The run cost €0\.23$/,
  ]) {
    expect(screen.getByText(words)).toBeTruthy();
  }
  expect(screen.queryByText(/Not available/)).toBeNull();
});

it('says what is not available, and why', () => {
  show(run(), paused);
  expect(screen.getByText(/does not report how much memory its GPU uses/)).toBeTruthy();
  expect(screen.getByText(/does not report how busy its GPU is/)).toBeTruthy();
  expect(screen.getByRole('link', { name: 'Open the prices' })).toBeTruthy();
  expect(screen.getByText(/stood still 1 time, for 21 s in all/)).toBeTruthy();
});

it('says that a run costs nothing when its price is zero', () => {
  show(run({ ...EUROS, price_per_hour_micros: '0' }), paused);
  expect(screen.getByText(/costs nothing: the price of its GPU is 0 an hour/)).toBeTruthy();
});

it('waits for the first steps', () => {
  show(run({ state: 'running', ended_at: null, ...EUROS }), gpu.slice(0, 1));
  expect(screen.getByText(/measured during the first steps/)).toBeTruthy();
  expect(screen.getByText(/counted from the first step on/)).toBeTruthy();
});

it('says so when a run ended before its first step', () => {
  show(run({ state: 'failed', ...EUROS }), gpu.slice(0, 1));
  expect(screen.getAllByText(/ended before its first step/)).toHaveLength(4);
});

it('shows candidates side by side, and keeps the last values when the connection drops', async () => {
  vi.useFakeTimers({ shouldAdvanceTime: true });
  const other = '01900000-0000-7000-8000-0000000000a2';
  let isDown = false;
  const request = vi.fn<Bridge['request']>(async ({ path }) => {
    if (isDown) throw new Error('The connection was lost.');
    const isOther = path.includes(other);
    const after = Number(new URL(path, 'http://engine').searchParams.get('after') ?? 0);
    const events = (isOther ? paused : gpu).filter((event) => event.seq > after);
    return {
      status: 200,
      contentType: 'application/json',
      body: JSON.stringify({ state: 'running', events, more: false }),
    };
  });
  window.nx = { request } as unknown as NonNullable<typeof window.nx>;
  render(
    <MemoryRouter>
      <LaunchCharts
        runs={[
          run(),
          run({ id: other, name: 'Second', model_id: 'sample-3b', model_name: 'Sample 3B' }),
        ]}
      />
    </MemoryRouter>,
  );
  const list = screen.getByRole('list', { name: 'Candidates' });
  expect(await within(list).findByText(/lowest at step 42/)).toBeTruthy();
  expect(await within(list).findByText(/lowest at step 30/)).toBeTruthy();
  for (const name of ['Sample 7B: Sample run', 'Sample 3B: Second']) {
    expect(within(list).getByRole('heading', { name })).toBeTruthy();
  }
  expect(screen.getByText('Do not compare the loss of different base models')).toBeTruthy();

  isDown = true;
  await vi.advanceTimersByTimeAsync(2_500);
  await waitFor(() =>
    expect(within(list).getAllByText(/These are the values of .+/)).toHaveLength(2),
  );
  expect(within(list).getByText(/lowest at step 42/)).toBeTruthy();

  fireEvent.click(screen.getByRole('radio', { name: 'Speed' }));
  expect(within(list).getAllByText('Is the run as fast as expected?')).toHaveLength(2);
  expect(screen.queryByText('Do not compare the loss of different base models')).toBeNull();
});
