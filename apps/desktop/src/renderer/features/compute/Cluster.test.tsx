import { cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { MemoryRouter } from 'react-router';
import { afterEach, beforeAll, expect, it, vi } from 'vitest';
import type { Bridge } from '../../../shared/bridge';
import { type MyRights, RightsProvider } from '../../app/rights';
import { ComputeScreen } from './ComputeScreen';
import { type ClusterOverview, type ClusterRun, expectedIn } from './words';

// jsdom has no dialogs.
beforeAll(() => {
  HTMLDialogElement.prototype.showModal ??= function showModal(this: HTMLDialogElement) {
    this.open = true;
  };
  HTMLDialogElement.prototype.close ??= function close(this: HTMLDialogElement) {
    this.open = false;
  };
});

afterEach(() => {
  cleanup();
  window.nx = undefined;
});

const run = (values: Partial<ClusterRun>): ClusterRun => ({
  run_id: 'run-1',
  name: 'Sample claims',
  unit: 'Claims',
  priority: 'normal',
  created_at: '2026-12-25T09:00:00Z',
  is_at_work: true,
  is_protected: false,
  interruptions: 0,
  place: null,
  reason: null,
  next_step: null,
  expected_start: null,
  expected_end: null,
  may_change: true,
  ...values,
});

const overview: ClusterOverview = {
  gpus: 4,
  gpu_name: 'Sample GPU',
  in_use: 4,
  shared: 1,
  shares: [
    { unit: 'Claims', gpus: 1, now: 2, in_use: 3, waiting: 1 },
    { unit: 'Sales', gpus: 2, now: 1, in_use: 1, waiting: 1 },
  ],
  runs: [
    run({ interruptions: 3, is_protected: true }),
    run({
      run_id: 'run-2',
      name: 'Sample letters',
      is_at_work: false,
      place: 1,
      reason: 'It is the next one of Claims.',
    }),
    run({
      run_id: null,
      name: null,
      unit: 'Sales',
      is_at_work: false,
      place: 1,
      may_change: false,
    }),
  ],
  note: null,
  software: null,
};

const software = {
  version: '2026.12.1',
  size_bytes: 3_000_000_000,
  missing_bytes: 3_000_000_000,
  hosts: ['download.sample.example', 'files.sample.example'],
  step: null,
  problem: null,
  next_step: null,
};

const PATH = '/api/v1/compute/cluster';

function playEngine(state: object, answers: Record<string, unknown> = {}) {
  const request = vi.fn<Bridge['request']>(async ({ method, path }) => {
    const found = method === 'GET' && path === PATH ? state : answers[`${method} ${path}`];
    return {
      status: found ? 200 : 404,
      contentType: 'application/json',
      body: JSON.stringify(found ?? {}),
    };
  });
  window.nx = { request, subscribe: () => () => {} } as unknown as Bridge;
  return request;
}

const ready = { is_set_up: true, overview, problem: null, next_step: null };

function show(mine: MyRights | null = null) {
  render(
    <MemoryRouter>
      <RightsProvider mine={mine}>
        <ComputeScreen query={new URLSearchParams('tab=cluster')} />
      </RightsProvider>
    </MemoryRouter>,
  );
}

it('shows whose the GPUs are, and why each run waits', async () => {
  playEngine(ready);
  show();
  const shares = await screen.findByRole('grid', { name: 'Shares of the business units' });
  expect(within(shares).getByText('2 until its runs have ended')).toBeTruthy();
  expect(within(shares).getByText('1 until others have ended runs')).toBeTruthy();
  const runs = screen.getByRole('grid', { name: 'Runs at work and in the queue' });
  expect(within(runs).getAllByText('Waits, number 1')).toHaveLength(2);
  expect(within(runs).getByText('It is the next one of Claims.')).toBeTruthy();
  expect(within(runs).getByText(/Interrupted 3 times so far/).textContent).toContain(
    'No run of its unit interrupts it again.',
  );
  // Whoever may not see the project learns only that there is a run.
  expect(within(runs).getByText('A run of another project')).toBeTruthy();
  expect(within(runs).getAllByRole('button')).toHaveLength(2);
});

it('changes the share of a unit', async () => {
  const request = playEngine(ready, { [`PUT ${PATH}/shares`]: overview });
  show();
  fireEvent.click(await screen.findByRole('button', { name: 'Change the share of Claims' }));
  const dialog = screen.getByRole('dialog');
  const field = within(dialog).getByLabelText('GPUs');
  fireEvent.change(field, { target: { value: '1.5' } });
  fireEvent.click(within(dialog).getByRole('button', { name: 'Save the share' }));
  expect(await within(dialog).findByText(/Enter a whole number/)).toBeTruthy();
  fireEvent.change(field, { target: { value: '0' } });
  fireEvent.click(within(dialog).getByRole('button', { name: 'Save the share' }));
  await waitFor(() => expect(screen.queryByRole('dialog')).toBeNull());
  const sent = request.mock.calls.map(([it]) => it).find((it) => it.method === 'PUT');
  expect(JSON.parse(sent?.body ?? '')).toEqual({ unit: 'Claims', gpus: 0 });
});

it('makes a run urgent', async () => {
  const request = playEngine(ready, { [`PUT ${PATH}/runs/run-2/priority`]: { id: 'run-2' } });
  show();
  fireEvent.click(
    await screen.findByRole('button', { name: 'Priority of Sample letters: Normal. Change' }),
  );
  const dialog = screen.getByRole('dialog');
  fireEvent.change(within(dialog).getByLabelText('Priority'), { target: { value: 'urgent' } });
  expect(within(dialog).getByText(/it interrupts another run of the unit/)).toBeTruthy();
  fireEvent.click(within(dialog).getByRole('button', { name: 'Save the priority' }));
  await waitFor(() => expect(screen.queryByRole('dialog')).toBeNull());
  const sent = request.mock.calls.map(([it]) => it).find((it) => it.method === 'PUT');
  expect(JSON.parse(sent?.body ?? '')).toEqual({ priority: 'urgent' });
});

it('leaves the shares to those who manage the server', async () => {
  playEngine(ready);
  show({ everywhere: ['look'], projects: [], people_sign_in: true });
  await screen.findByRole('grid', { name: 'Shares of the business units' });
  expect(screen.queryByRole('button', { name: /share/i })).toBeNull();
});

it('loads the training software after the addresses were seen', async () => {
  const loading = { ...software, missing_bytes: 1e9, step: 'Loading the training software' };
  const state = { ...ready, overview: { ...overview, software } };
  const request = playEngine(state, { [`POST ${PATH}/software`]: overview });
  show();
  fireEvent.click(await screen.findByRole('button', { name: 'Load version 2026.12.1' }));
  const dialog = screen.getByRole('alertdialog');
  expect(within(dialog).getByText('download.sample.example, files.sample.example')).toBeTruthy();
  expect(within(dialog).getByText(/NVIDIA/)).toBeTruthy();
  expect(request.mock.calls.some(([it]) => it.method === 'POST')).toBe(false);
  state.overview = { ...overview, software: loading as never };
  fireEvent.click(within(dialog).getByRole('button', { name: 'Allow and load' }));
  expect(await screen.findByRole('progressbar')).toBeTruthy();
  expect(screen.queryByRole('button', { name: /Load version/ })).toBeNull();
});

it('says why the training software is not there', async () => {
  const problem = 'The app works offline, so it did not connect to download.sample.example.';
  const failed = { ...software, problem, next_step: 'Switch the offline mode off.' };
  playEngine({ ...ready, overview: { ...overview, software: failed } });
  show({ everywhere: ['look'], projects: [], people_sign_in: true });
  expect(await screen.findByText(problem)).toBeTruthy();
  expect(screen.getByText(/Ask an admin to load it/)).toBeTruthy();
  expect(screen.queryByRole('button', { name: /Load version/ })).toBeNull();
});

it('says what is wrong with the cluster', async () => {
  const problem = 'The cluster has no queue for runs: Kueue is missing, or it is too old.';
  playEngine({ is_set_up: true, overview: null, problem, next_step: 'Ask the administrator.' });
  show();
  expect(await screen.findByText(problem)).toBeTruthy();
  expect(screen.getByRole('button', { name: 'Try again' })).toBeTruthy();
});

it('explains itself where there is no cluster', async () => {
  playEngine({ is_set_up: false, overview: null, problem: null, next_step: null });
  show();
  expect(await screen.findByText('No shared GPUs here')).toBeTruthy();
});

it('rounds the expected times', () => {
  const now = Date.parse('2026-12-25T09:00:00Z');
  expect(expectedIn('Starts', null, now)).toBe('Not known yet');
  expect(expectedIn('Starts', '2026-12-25T08:00:00Z', now)).toBe('Starts soon');
  expect(expectedIn('Ends', '2026-12-25T11:00:20Z', now)).toMatch(/^Ends in about 2 h/);
});
