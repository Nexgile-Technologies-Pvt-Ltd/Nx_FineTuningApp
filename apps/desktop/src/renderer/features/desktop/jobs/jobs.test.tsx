import { cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { afterEach, beforeAll, beforeEach, expect, it, vi } from 'vitest';
import type { BackgroundSettings, EndedRun, NxBridge } from '../../../../preload/contract';
import { BackgroundCard } from './BackgroundCard';
import { WhileAway } from './WhileAway';

// jsdom has no dialogs.
beforeAll(() => {
  HTMLDialogElement.prototype.showModal ??= function showModal(this: HTMLDialogElement) {
    this.open = true;
  };
  HTMLDialogElement.prototype.close ??= function close(this: HTMLDialogElement) {
    this.open = false;
  };
});

const job = (values: object) => ({
  id: 'one',
  kind: 'sample',
  title: 'Sample: Train Claims',
  state: 'paused',
  project_id: null,
  screen_path: null,
  done: '4',
  total: '10',
  note: null,
  seconds_left: null,
  seconds: 100,
  code: 'core.job_interrupted',
  reason: 'The app or the computer stopped. About 12 minutes of work are lost.',
  next_step: 'Let it go on from the last saved point, or stop it.',
  can_pause: true,
  can_start_again: false,
  stopping: null,
  is_saved: true,
  created_at: '2026-12-25T01:00:00Z',
  started_at: '2026-12-25T01:00:00Z',
  finished_at: null,
  changed_at: '2026-12-25T01:00:00Z',
  ...values,
});

let jobs: ReturnType<typeof job>[];
let runs: EndedRun[];
let away: string | null;
let fails: boolean;
const calls: string[] = [];
const seen = vi.fn(async () => undefined);
let settings: BackgroundSettings;

beforeEach(() => {
  jobs = [];
  runs = [];
  away = null;
  fails = false;
  calls.length = 0;
  seen.mockClear();
  settings = { keepAwake: 'plugged_in', startAtLogin: false };
  const request: NxBridge['request'] = async ({ method, path }) => {
    const url = new URL(path, 'http://engine');
    const state = url.searchParams.get('state');
    if (method === 'POST') calls.push(url.pathname.split('/').slice(5).join(' '));
    if (method === 'POST' && fails) {
      const body = { status: 409, code: 'x', detail: 'It has ended.', next_step: 'Look at it.' };
      return { status: 409, contentType: 'application/problem+json', body: JSON.stringify(body) };
    }
    const items = jobs.filter((one) => (state === 'paused') === (one.state === 'paused'));
    const answer = method === 'GET' ? { items, next_cursor: null } : jobs[0];
    return { status: 200, contentType: 'application/json', body: JSON.stringify(answer) };
  };
  window.nx = {
    request,
    background: {
      away: async () => away,
      endedRuns: async () => runs,
      seen,
      settings: async () => settings,
      change: async (part: Partial<BackgroundSettings>) => {
        settings = { ...settings, ...part };
        return settings;
      },
    },
  } as unknown as NonNullable<typeof window.nx>;
});
afterEach(() => {
  cleanup();
  window.nx = undefined;
});

const press = (name: string) => fireEvent.click(screen.getByRole('button', { name }));

it('offers to go on after a power cut, and shows the time that is lost', async () => {
  jobs = [job({})];
  render(<WhileAway />);
  const dialog = await screen.findByRole('dialog', { name: 'Some work was interrupted' });
  expect(within(dialog).getByText(/About 12 minutes of work are lost/)).toBeTruthy();
  press('Go on from the last saved point');
  await waitFor(() => expect(screen.queryByRole('dialog')).toBeNull());
  expect(calls).toEqual(['one resume']);
  expect(seen).toHaveBeenCalledOnce();
});

it('leaves the work paused when the user wants that', async () => {
  jobs = [job({}), job({ id: 'two', title: 'Sample: Read files' })];
  render(<WhileAway />);
  await screen.findByRole('dialog');
  const second = screen.getByText('Sample: Read files').closest('li') as HTMLElement;
  fireEvent.click(within(second).getByRole('button', { name: 'Go on' }));
  await within(second).findByText('It goes on.');
  press('Leave paused');
  expect(calls).toEqual(['two resume']);
  expect(screen.queryByRole('dialog')).toBeNull();
});

it('says why a job cannot go on', async () => {
  jobs = [job({})];
  fails = true;
  render(<WhileAway />);
  await screen.findByRole('dialog');
  press('Go on from the last saved point');
  expect(await screen.findByText('It has ended.')).toBeTruthy();
  expect(screen.getByRole('dialog')).toBeTruthy();
});

it('tells what ended while the window was closed, and nothing older', async () => {
  away = '2026-12-25T02:00:00Z';
  const end = { code: null, reason: null, next_step: null, state: 'succeeded' };
  jobs = [
    job({ ...end, id: 'old', title: 'Old', finished_at: '2026-12-25T01:59:00Z' }),
    job({ ...end, screen_path: '/training/runs/1', finished_at: '2026-12-25T03:00:00Z' }),
    job({
      ...end,
      id: 'c',
      title: 'Mine',
      state: 'cancelled',
      finished_at: '2026-12-25T03:00:00Z',
    }),
    job({ state: 'paused', code: null, title: 'Paused by the user' }),
  ];
  render(<WhileAway />);
  await screen.findByRole('dialog', { name: 'While the window was closed' });
  expect(screen.getByRole('link').getAttribute('href')).toBe('#/training/runs/1');
  for (const title of ['Old', 'Mine', 'Paused by the user'])
    expect(screen.queryByText(title)).toBeNull();
  press('Continue');
  expect(seen).toHaveBeenCalledOnce();
});

it('tells about training runs, which are not in the list of jobs', async () => {
  away = '2026-12-25T02:00:00Z';
  runs = [
    {
      id: 'run:1',
      title: 'Train Claims: Sample 4B',
      state: 'failed',
      reason: 'The GPU ran out of memory.',
      next_step: 'Choose a smaller batch.',
      screen_path: '/training/runs/1',
      finished_at: '2026-12-25T03:00:00Z',
    },
  ];
  render(<WhileAway />);
  const dialog = await screen.findByRole('dialog', { name: 'While the window was closed' });
  expect(within(dialog).getByText('Failed')).toBeTruthy();
  expect(within(dialog).getByText(/The GPU ran out of memory\. Choose a smaller/)).toBeTruthy();
  const link = within(dialog).getByRole('link', { name: 'Train Claims: Sample 4B' });
  expect(link.getAttribute('href')).toBe('#/training/runs/1');
});

it('stays quiet when nothing happened', async () => {
  jobs = [job({ code: null })];
  const { container } = render(<WhileAway />);
  await new Promise((resolve) => setTimeout(resolve, 50));
  expect(container.innerHTML).toBe('');
});

it('changes the settings, and says what they cost', async () => {
  render(<BackgroundCard />);
  fireEvent.click(await screen.findByLabelText('Always'));
  await waitFor(() => expect(settings.keepAwake).toBe('always'));
  expect(screen.getByText(/The battery empties faster/)).toBeTruthy();
  fireEvent.click(screen.getByLabelText('Go on with jobs after a restart of the computer'));
  await waitFor(() => expect(settings.startAtLogin).toBe(true));
});

it('leaves out what a development build or a browser cannot do', async () => {
  settings = { keepAwake: 'never', startAtLogin: null };
  const { container } = render(<BackgroundCard />);
  await screen.findByLabelText('Never');
  expect(screen.queryByRole('checkbox')).toBeNull();
  cleanup();
  window.nx = undefined;
  render(<BackgroundCard />);
  expect(container.innerHTML).toBe('');
});
