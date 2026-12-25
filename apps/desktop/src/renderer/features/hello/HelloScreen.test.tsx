import { cleanup, fireEvent, render, screen } from '@testing-library/react';
import { afterEach, expect, it, vi } from 'vitest';
import type { Bridge } from '../../../shared/bridge';
import { HelloScreen } from './HelloScreen';

const greeting = {
  id: '0193f000-0000-7000-8000-000000000000',
  name: 'Ada',
  message: 'Hello, Ada.',
  created_at: '2026-12-25T09:00:00Z',
};

/** Play the engine: answer each request with what `answers` returns for its method. */
function playEngine(answers: Record<string, () => [status: number, body: unknown]>) {
  const request = vi.fn<Bridge['request']>(async ({ method }) => {
    const [status, body] = answers[method]?.() ?? [404, {}];
    return { status, contentType: 'application/json', body: JSON.stringify(body) };
  });
  window.nx = { request };
  return request;
}

afterEach(() => {
  cleanup();
  window.nx = undefined;
});

it('shows an empty state, then the new greeting', async () => {
  const saved: unknown[] = [];
  const request = playEngine({
    GET: () => [200, { items: saved, next_cursor: null }],
    POST: () => {
      saved.push(greeting);
      return [201, greeting];
    },
  });
  render(<HelloScreen />);
  await screen.findByText(/No greetings yet/);
  fireEvent.change(screen.getByLabelText('Name'), { target: { value: 'Ada' } });
  fireEvent.click(screen.getByRole('button', { name: 'Greet' }));
  await screen.findByText(/Hello, Ada\./);
  expect(request).toHaveBeenCalledWith({
    method: 'POST',
    path: '/api/v1/hello/greetings',
    body: JSON.stringify({ name: 'Ada' }),
  });
});

it('shows the reason and the next step when the engine refuses', async () => {
  playEngine({
    GET: () => [200, { items: [], next_cursor: null }],
    POST: () => [
      422,
      {
        title: 'Not valid',
        status: 422,
        code: 'hello.name_missing',
        detail: 'The name is empty.',
        next_step: 'Type a name.',
      },
    ],
  });
  render(<HelloScreen />);
  fireEvent.click(await screen.findByRole('button', { name: 'Greet' }));
  const alert = await screen.findByRole('alert');
  expect(alert.textContent).toContain('The name is empty.');
  expect(alert.textContent).toContain('Type a name.');
});
