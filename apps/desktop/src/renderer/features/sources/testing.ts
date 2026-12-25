/** What the tests of this folder share. It is not part of the app. */
import { fireEvent, screen } from '@testing-library/react';
import type { NxBridge } from '../../../preload/contract';

export type Answer = (path: URL, body: unknown) => [status: number, body: unknown] | undefined;

/**
 * Plays the engine and the desktop shell. `answers` has the method and the path without
 * `/api/v1/sources`. An answer that is a string stands for a picture.
 */
export function play(answers: Record<string, Answer>) {
  const calls: { call: string; query: URLSearchParams; body: unknown }[] = [];
  const request: NxBridge['request'] = async ({ method, path, body }) => {
    const url = new URL(path, 'http://engine.invalid');
    const call = `${method} ${url.pathname.replace('/api/v1/sources', '')}`;
    const sent: unknown = body ? JSON.parse(body) : null;
    calls.push({ call, query: url.searchParams, body: sent });
    const [status, answer] = answers[call]?.(url, sent) ?? [404, {}];
    if (typeof answer === 'string') return { status, contentType: 'image/png', body: answer };
    return { status, contentType: 'application/json', body: JSON.stringify(answer) };
  };
  const bridge = { request } as NxBridge;
  window.nx = bridge;
  return { calls, bridge };
}

export const list = (...items: unknown[]) => ({ items, next_cursor: null });

/** Answers the question that a source without its own permissions comes with. */
export function onlyTheProject() {
  fireEvent.click(screen.getByLabelText(/^Only the people of this project/));
}
