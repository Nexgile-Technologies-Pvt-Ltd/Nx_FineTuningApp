import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { MemoryRouter } from 'react-router';
import { afterEach, expect, it, vi } from 'vitest';
import type { Bridge } from '../../../shared/bridge';
import { WorkspaceKeyCard, WorkspaceLockedScreen } from './WorkspaceKey';

// The simulated browser has no dialogs yet.
HTMLDialogElement.prototype.showModal ??= function showModal(this: HTMLDialogElement) {
  this.open = true;
};
HTMLDialogElement.prototype.close ??= function close(this: HTMLDialogElement) {
  this.open = false;
};

// Every key in this file is made up.
const RECOVERY_KEY = 'AAAA-BBBB-CCCC-DDDD-EEEE-FFFF-GGGG-HHHH-JK12';

const open = {
  is_open: true,
  lock: null,
  detail: null,
  next_step: null,
  store: 'macOS Keychain',
  key_is_saved: true,
  recovery_key_made_at: null as string | null,
};

const locked = (lock: string) => ({
  ...open,
  is_open: false,
  key_is_saved: false,
  lock,
  detail: 'The key is not on this computer.',
  next_step: 'Do the next thing.',
});

type Answer = [status: number, body: unknown];

function playEngine(answers: Record<string, () => Answer>) {
  const request = vi.fn<Bridge['request']>(async ({ method, path }) => {
    const plain = path.replace('/api/v1/security/workspace-key', '');
    const [status, value] = answers[`${method} ${plain}`]?.() ?? [404, {}];
    return { status, contentType: 'application/json', body: JSON.stringify(value) };
  });
  window.nx = { request };
  return request;
}

const sent = (request: ReturnType<typeof playEngine>, path: string) =>
  request.mock.calls.filter(([it]) => it.path.endsWith(path)).map(([it]) => it.body);

function show(lock: string, answers: Record<string, () => Answer> = {}) {
  const onSolved = vi.fn();
  const request = playEngine({ 'GET ': () => [200, locked(lock)], ...answers });
  render(
    <MemoryRouter>
      <WorkspaceLockedScreen onSolved={onSolved} />
    </MemoryRouter>,
  );
  return { onSolved, request };
}

afterEach(() => {
  cleanup();
  window.nx = undefined;
});

it('opens the workspace with the recovery key', async () => {
  let answer: Answer = [
    400,
    {
      status: 400,
      title: 'x',
      code: 'security.wrong_recovery_key',
      detail: 'There is a typing mistake in the recovery key.',
      next_step: 'Compare it with your copy.',
    },
  ];
  const { onSolved, request } = show('needs_recovery_key', { 'POST /recover': () => answer });
  const field = await screen.findByLabelText(/^Recovery key/);
  const button = screen.getByRole('button', { name: 'Open the workspace' });
  fireEvent.click(button);
  await screen.findByText('Enter the recovery key.');
  expect(sent(request, '/recover')).toEqual([]);

  fireEvent.change(field, { target: { value: 'aaaa' } });
  fireEvent.click(button);
  await screen.findByText(/typing mistake/);
  screen.getByText(/Compare it with your copy\./);
  expect(onSolved).not.toHaveBeenCalled();

  answer = [200, open];
  fireEvent.change(field, { target: { value: RECOVERY_KEY.toLowerCase() } });
  fireEvent.click(button);
  await waitFor(() => expect(onSolved).toHaveBeenCalled());
  expect(sent(request, '/recover').at(-1)).toBe(
    JSON.stringify({ recovery_key: RECOVERY_KEY.toLowerCase() }),
  );
});

it('asks the system to unlock its store', async () => {
  const { onSolved } = show('store_locked', { 'POST /unlock-store': () => [200, open] });
  fireEvent.click(await screen.findByRole('button', { name: 'Unlock the store' }));
  await waitFor(() => expect(onSolved).toHaveBeenCalled());
});

it('gives a recovery key on a computer without a secret store', async () => {
  const { onSolved, request } = show('no_store', {
    'POST /recovery-key': () => [200, { recovery_key: RECOVERY_KEY }],
    'POST /recovery-key/confirm': () => [200, open],
  });
  fireEvent.click(await screen.findByRole('button', { name: 'Make a recovery key' }));
  await screen.findByText(RECOVERY_KEY);
  fireEvent.click(screen.getByRole('button', { name: 'I have saved it' }));
  await screen.findByText('Type the last group of the key.');
  fireEvent.change(screen.getByLabelText(/^Last group/), { target: { value: 'jk12' } });
  fireEvent.click(screen.getByRole('button', { name: 'I have saved it' }));
  await waitFor(() => expect(onSolved).toHaveBeenCalled());
  expect(sent(request, '/confirm')).toEqual([JSON.stringify({ last_group: 'jk12' })]);
  expect(screen.queryByText(RECOVERY_KEY)).toBeNull();
});

it('says plainly when the key is lost', async () => {
  show('key_lost');
  await screen.findByText('The key of this workspace is not on this computer.');
  screen.getByText(/Do the next thing\./);
  expect(screen.queryByRole('textbox')).toBeNull();
});

it('reminds of the recovery key until there is one', async () => {
  let status = open;
  playEngine({
    'GET ': () => [200, status],
    'POST /recovery-key': () => [200, { recovery_key: RECOVERY_KEY }],
    'POST /recovery-key/confirm': () => {
      status = { ...open, recovery_key_made_at: '2026-12-25T09:00:00Z' };
      return [200, status];
    },
  });
  render(<WorkspaceKeyCard />);
  await screen.findByText('You have no recovery key yet.');
  screen.getByText('macOS Keychain');
  fireEvent.click(screen.getByRole('button', { name: 'Make a recovery key' }));
  await screen.findByText(RECOVERY_KEY);
  fireEvent.change(screen.getByLabelText(/^Last group/), { target: { value: 'JK12' } });
  fireEvent.click(screen.getByRole('button', { name: 'I have saved it' }));
  await screen.findByRole('button', { name: 'Replace the recovery key' });
  expect(screen.queryByText('You have no recovery key yet.')).toBeNull();
});
