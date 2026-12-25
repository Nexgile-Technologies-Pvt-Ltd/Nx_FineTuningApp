/** What the tests of this module share. Everything in it is made up. */
import { render } from '@testing-library/react';
import type { ReactElement } from 'react';
import { MemoryRouter } from 'react-router';
import { vi } from 'vitest';
import type { NxBridge } from '../../../preload/contract';

export const API = '/api/v1/curation';
export const PROJECT = '01900000-0000-7000-8000-0000000000aa';
export const ID = '01900000-0000-7000-8000-000000000001';
export const AT = '2026-12-25T09:00:00Z';
export const query = new URLSearchParams({ project: PROJECT });

type Listener = Parameters<NxBridge['events']['subscribe']>[1];
const listening = new Set<Listener>();

/** Say that something happened to a job, as the engine does. */
export function sayJobChanged(id: string) {
  for (const onEvent of [...listening]) onEvent({ id: '1', topic: 'jobs.changed', data: { id } });
}

type Answer = unknown | ((body: unknown) => unknown);

/** Play the engine: `answers` holds one answer for each "METHOD path" without the query. */
export function playEngine(answers: Record<string, Answer>) {
  const sent: { call: string; body: unknown }[] = [];
  const request = vi.fn<NxBridge['request']>(async ({ method, path, body }) => {
    const call = `${method} ${path.split('?')[0]}`;
    const data = body ? JSON.parse(body) : null;
    sent.push({ call, body: data });
    if (!(call in answers)) throw new Error(`no answer for ${call}`);
    const answer = answers[call];
    const value = typeof answer === 'function' ? answer(data) : answer;
    return { status: 200, contentType: 'application/json', body: JSON.stringify(value) };
  });
  const subscribe: NxBridge['events']['subscribe'] = (_, onEvent) => {
    listening.add(onEvent);
    return () => listening.delete(onEvent);
  };
  window.nx = { request, events: { subscribe } };
  return sent;
}

export function show(element: ReactElement) {
  return render(<MemoryRouter>{element}</MemoryRouter>);
}

// jsdom has no layout, so nothing ever changes its size. Charts are drawn in packages/ui.
globalThis.ResizeObserver ??= class {
  observe() {}
  unobserve() {}
  disconnect() {}
};

// jsdom has no dialogs. The real ones are tested in a browser, in packages/ui.
HTMLDialogElement.prototype.showModal = function showModal() {
  this.open = true;
};
HTMLDialogElement.prototype.close = function close() {
  this.open = false;
};
