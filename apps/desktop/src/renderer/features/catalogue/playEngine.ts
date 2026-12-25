/** For tests only: play the engine, and give the simulated browser the dialogs that it lacks. */
import { vi } from 'vitest';
import type { Bridge } from '../../../shared/bridge';

HTMLDialogElement.prototype.showModal ??= function showModal(this: HTMLDialogElement) {
  this.open = true;
};
HTMLDialogElement.prototype.close ??= function close(this: HTMLDialogElement) {
  this.open = false;
};

export type Answer = [status: number, body: unknown];
/** The key is the method and the path behind `/api/v1/catalogue`, without the query. */
export type Answers = Record<string, (sent: string | null, query: URLSearchParams) => Answer>;

export function playEngine(answers: Answers) {
  const request = vi.fn<Bridge['request']>(async ({ method, path, body }) => {
    const [plain, query] = path.split('?');
    const answer = answers[`${method} ${plain?.replace('/api/v1/catalogue', '')}`];
    const [status, value] = answer?.(body, new URLSearchParams(query)) ?? [
      404,
      { code: 'test.no_answer', detail: `${method} ${path}`, next_step: 'Add an answer.' },
    ];
    return { status, contentType: 'application/json', body: JSON.stringify(value) };
  });
  window.nx = { request } as unknown as Bridge;
  return request;
}
