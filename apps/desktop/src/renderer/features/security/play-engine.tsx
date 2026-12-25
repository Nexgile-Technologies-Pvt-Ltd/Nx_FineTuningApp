/** For tests: plays the engine, and shows a screen as the app does. */
import { render } from '@testing-library/react';
import type { ReactElement } from 'react';
import { MemoryRouter } from 'react-router';
import { vi } from 'vitest';
import type { Bridge } from '../../../shared/bridge';

// The simulated browser has no dialogs yet.
HTMLDialogElement.prototype.showModal ??= function showModal(this: HTMLDialogElement) {
  this.open = true;
};
HTMLDialogElement.prototype.close ??= function close(this: HTMLDialogElement) {
  this.open = false;
};

/** What the user of the desktop app may do. */
export const everything = {
  everywhere: ['look', 'manage'],
  projects: [],
  people_sign_in: false,
};

export type Answer = [status: number, body: unknown];

/** Play the engine. The key is the method and the path without the query. */
export function playEngine(answers: Record<string, (body: string | null) => Answer>) {
  const request = vi.fn<Bridge['request']>(async ({ method, path, body }) => {
    const plain = path.split('?')[0]?.replace('/api/v1/security', '');
    const known: typeof answers = { 'GET /my-rights': () => [200, everything], ...answers };
    const [status, value] = known[`${method} ${plain}`]?.(body) ?? [404, {}];
    return { status, contentType: 'application/json', body: JSON.stringify(value) };
  });
  window.nx = { request };
  return request;
}

export function open(screenUnderTest: ReactElement) {
  render(<MemoryRouter>{screenUnderTest}</MemoryRouter>);
}
