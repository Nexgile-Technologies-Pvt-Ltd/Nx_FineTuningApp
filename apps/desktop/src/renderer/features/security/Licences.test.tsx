import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { afterEach, expect, it, vi } from 'vitest';
import type { Bridge } from '../../../shared/bridge';
import { LicencesCard } from './Licences';

// The simulated browser has no dialogs yet.
HTMLDialogElement.prototype.showModal ??= function showModal(this: HTMLDialogElement) {
  this.open = true;
};
HTMLDialogElement.prototype.close ??= function close(this: HTMLDialogElement) {
  this.open = false;
};

// Every part in this file is made up.
const sample = { version: '1.0.0', licence: 'MIT', found_in: 'The app', url: '', has_text: true };
const parts = [
  { ...sample, number: 0, name: 'sample-table' },
  { ...sample, number: 1, name: 'sample-door', licence: '', version: '', has_text: false },
  { ...sample, number: 2, name: 'sample-gpu', found_in: 'Training pack', has_text: false },
];

function playEngine(answers: Record<string, [status: number, body: unknown]>) {
  const request = vi.fn<Bridge['request']>(async ({ path }) => {
    const [status, value] = answers[path.replace('/api/v1/security', '')] ?? [404, {}];
    return { status, contentType: 'application/json', body: JSON.stringify(value) };
  });
  window.nx = { request };
  return request;
}

afterEach(() => {
  cleanup();
  window.nx = undefined;
});

it('names the makers of SQLCipher without a click, and asks for the list only when needed', () => {
  const request = playEngine({});
  render(<LicencesCard />);
  screen.getByText(/SQLCipher, copyright © 2008–2024 ZETETIC LLC/);
  expect(request).not.toHaveBeenCalled();
});

it('lists every part, finds one, and shows its text', async () => {
  playEngine({ '/licences': [200, parts], '/licences/0': [200, { text: 'Do what you like.' }] });
  render(<LicencesCard />);
  fireEvent.click(screen.getByRole('button', { name: 'Show all licences' }));
  await screen.findByText('3 of 3 parts');
  fireEvent.change(screen.getByRole('searchbox'), { target: { value: 'mit TABLE' } });
  await screen.findByText('1 of 3 parts');
  fireEvent.click(screen.getByText('sample-table'));
  await screen.findByText('Do what you like.');
});

it('says when a part brings no text, and why', async () => {
  playEngine({ '/licences': [200, parts] });
  render(<LicencesCard />);
  fireEvent.click(screen.getByRole('button', { name: 'Show all licences' }));
  fireEvent.click(await screen.findByText('sample-door'));
  await screen.findByText('Its maker sends no licence text with it.');
  fireEvent.click(screen.getByRole('button', { name: 'Close' }));
  fireEvent.click(screen.getByText('sample-gpu'));
  await screen.findByText(/comes with the add-on pack/);
});

it('says when this copy of the app has no list', async () => {
  const problem = {
    type: 'about:blank',
    title: 'The list of licences is missing',
    status: 500,
    code: 'security.licences_missing',
    detail: 'This copy of the app has no list of the licences of its parts.',
    next_step: 'Install the app again.',
  };
  playEngine({ '/licences': [500, problem] });
  render(<LicencesCard />);
  fireEvent.click(screen.getByRole('button', { name: 'Show all licences' }));
  await waitFor(() => screen.getByText(/has no list of the licences/));
});
