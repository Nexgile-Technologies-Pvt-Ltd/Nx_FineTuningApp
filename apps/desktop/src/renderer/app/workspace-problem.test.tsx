import { cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { afterEach, beforeAll, beforeEach, expect, it, vi } from 'vitest';
import type { Bridge } from '../../shared/bridge';
import { App } from './App';

beforeAll(() => {
  // jsdom has no `showModal`.
  HTMLDialogElement.prototype.showModal = function show() {
    this.open = true;
  };
  HTMLDialogElement.prototype.close = function close() {
    this.open = false;
  };
  window.scrollTo = () => undefined;
});

afterEach(() => {
  cleanup();
  window.nx = undefined;
});

let code: string | null;
const calls: string[] = [];

/** The engine with two workspaces. The first one has a problem until something is done. */
const request = vi.fn<Bridge['request']>(async ({ method, path, body }) => {
  const [, address = ''] = path.split('/api/v1/core');
  if (method !== 'GET') calls.push(`${method} ${address} ${body ?? ''}`.trim());
  const problem = { type: 'about:blank', title: '', status: 507, code, detail: 'It is damaged.' };
  const answers: Record<string, unknown> = {
    '/status': {
      version: '0.0.0',
      modules: [],
      sample_data_from: [],
      workspace: null,
      workspace_problem: code && { ...problem, next_step: 'Go back to a copy.' },
    },
    '/workspaces': [
      { id: 'w1', name: 'Sample: Claims', folder: '/data/claims', is_open: false },
      { id: null, name: null, folder: '/gone', is_open: false },
      { id: 'w2', name: 'Sample: Other', folder: '/data/other', is_open: false },
    ],
    '/workspaces/w1/backups': [
      { made_at: '2026-12-24T09:00:00Z', reason: 'daily', size_bytes: '1000' },
    ],
  };
  if (method !== 'GET') code = null;
  return {
    status: 200,
    contentType: 'application/json',
    body: JSON.stringify(answers[address] ?? {}),
  };
});

beforeEach(() => {
  calls.length = 0;
  window.nx = { request };
  window.location.hash = '#/settings';
});

const settings = () => screen.findByRole('heading', { level: 1, name: 'Settings' });

it('goes back to the last good copy of a damaged workspace, after a question', async () => {
  code = 'core.workspace_damaged';
  render(<App />);
  expect(await screen.findByText('It is damaged.')).toBeTruthy();
  expect(screen.queryByRole('navigation')).toBeNull();
  fireEvent.click(await screen.findByRole('button', { name: 'Go back to the last good copy' }));
  const dialog = within(await screen.findByRole('alertdialog'));
  expect(await dialog.findByText(/The newest copy is from Dec 24, 2026/)).toBeTruthy();
  expect(calls).toEqual([]);
  fireEvent.click(dialog.getByRole('button', { name: 'Go back' }));
  expect(await settings()).toBeTruthy();
  expect(calls).toEqual(['POST /workspaces/w1/restore']);
});

it('moves a workspace out of an unsafe folder', async () => {
  code = 'core.unsafe_folder';
  render(<App />);
  fireEvent.change(await screen.findByLabelText('New folder'), { target: { value: '/data/new' } });
  fireEvent.click(screen.getByRole('button', { name: 'Move the workspace' }));
  expect(await settings()).toBeTruthy();
  expect(calls).toEqual([
    'POST /workspaces/w1/move {"folder":"/data/new"}',
    'POST /workspaces/w1/open',
  ]);
});

it('offers the other workspaces for every other problem', async () => {
  code = 'core.workspace_too_new';
  render(<App />);
  expect(await screen.findByRole('button', { name: 'Try again' })).toBeTruthy();
  expect(screen.queryByRole('button', { name: 'Go back to the last good copy' })).toBeNull();
  fireEvent.click(screen.getByRole('button', { name: 'Open “Sample: Other”' }));
  await waitFor(() => expect(calls).toEqual(['POST /workspaces/w2/open']));
  expect(await settings()).toBeTruthy();
});
