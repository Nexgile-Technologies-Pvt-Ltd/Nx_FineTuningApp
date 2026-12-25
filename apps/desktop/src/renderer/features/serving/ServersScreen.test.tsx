import { cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { MemoryRouter } from 'react-router';
import { afterEach, beforeAll, expect, it, vi } from 'vitest';
import type { Bridge } from '../../../shared/bridge';
import { ServersScreen } from './ServersScreen';
import type { Server } from './words';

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

const ready: Server = {
  id: '01900000-0000-7000-8000-000000000001',
  name: 'v3',
  version_id: '01900000-0000-7000-8000-000000000002',
  base_model_id: null,
  line_id: null,
  purpose: 'test_chat',
  is_test: true,
  is_live: false,
  engine: 'llama_cpp',
  state: 'ready',
  step: null,
  precision: '4 bit',
  context_tokens: 8192,
  memory_bytes: 6_000_000_000,
  servers: 1,
  restarts: 0,
  created_at: '2026-12-25T09:00:00Z',
  ready_at: '2026-12-25T09:01:00Z',
  reason: null,
  next_step: null,
};

const open = () =>
  render(
    <MemoryRouter>
      <ServersScreen />
    </MemoryRouter>,
  );

function pretend(items: Server[]) {
  const calls: string[] = [];
  const request = vi.fn(async ({ method, path }: { method: string; path: string }) => {
    calls.push(`${method} ${path}`);
    return {
      status: 200,
      contentType: 'application/json',
      body: JSON.stringify(method === 'GET' ? { items } : { ...items[0], state: 'stopped' }),
    };
  });
  window.nx = { request } as unknown as Bridge;
  return calls;
}

it('says when nothing runs', async () => {
  pretend([]);
  open();
  expect(await screen.findByText('No model is running')).toBeTruthy();
});

it('marks a test in words, and stops it only after a question', async () => {
  const calls = pretend([ready]);
  open();
  const card = await screen.findByRole('region', { name: 'v3' });
  expect(within(card).getByText('Test, not released')).toBeTruthy();
  expect(within(card).getByText('4 bit')).toBeTruthy();

  fireEvent.click(within(card).getByRole('button', { name: 'Stop this model' }));
  const dialog = await screen.findByRole('alertdialog');
  expect(calls.some((call) => call.startsWith('POST'))).toBe(false);
  fireEvent.click(within(dialog).getByRole('button', { name: 'Stop the model' }));
  await waitFor(() => expect(calls).toContain(`POST /api/v1/serving/servers/${ready.id}/stop`));
});

it('never calls a released model a test', async () => {
  pretend([{ ...ready, purpose: 'production', is_test: false }]);
  open();
  expect(await screen.findByText('Answers real users')).toBeTruthy();
  expect(screen.queryByText('Test, not released')).toBeNull();
});

it('says why a model failed and what to do', async () => {
  pretend([
    {
      ...ready,
      state: 'failed',
      reason: 'The memory was not enough to load this model.',
      next_step: 'Close other programs, then try again.',
    },
  ]);
  open();
  expect(await screen.findByText('The memory was not enough to load this model.')).toBeTruthy();
  expect(screen.getByText('Close other programs, then try again.')).toBeTruthy();
  expect(screen.getByRole('button', { name: 'Take off the list' })).toBeTruthy();
});

it('shows what a model does while it starts', async () => {
  pretend([{ ...ready, state: 'starting', step: 'Loading the model' }]);
  open();
  expect(await screen.findByText('Loading the model…')).toBeTruthy();
  expect(screen.getByText('Starting')).toBeTruthy();
});
