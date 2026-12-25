import { afterEach, expect, it, vi } from 'vitest';
import { listen, listenCalmly, messages, MISSED } from './live';

afterEach(() => {
  window.nx = undefined;
  vi.useRealTimers();
  vi.unstubAllGlobals();
});

const stream = (...parts: string[]) =>
  new ReadableStream<Uint8Array>({
    start(controller) {
      for (const part of parts) controller.enqueue(new TextEncoder().encode(part));
      controller.close();
    },
  });

it('reads events that arrive in pieces, and skips the signs of life', async () => {
  const found = [];
  const pieces = [
    'id: 7\nevent: jobs.cha',
    'nged\ndata: {"id":"ü"}\n',
    '\n: still here\n\nid: 8\n\n',
  ];
  for await (const message of messages(stream(...pieces))) found.push(message);
  expect(found).toEqual([
    { id: '7', topic: 'jobs.changed', data: '{"id":"ü"}' },
    { id: null, topic: '', data: '' },
    { id: '8', topic: '', data: '' },
  ]);
});

it('passes on the first event at once, and those that follow together', () => {
  vi.useFakeTimers();
  let send: (topic: string) => void = () => undefined;
  const stop = vi.fn();
  const subscribe = vi.fn((_filter, onEvent) => {
    send = (topic) => onEvent({ id: '1', topic, data: {} });
    return stop;
  });
  window.nx = { request: vi.fn(), events: { subscribe } };
  const changed = vi.fn();
  const end = listenCalmly(['jobs'], changed);
  expect(subscribe.mock.calls[0]?.[0]).toEqual({ topics: ['jobs'] });
  send('jobs.changed');
  vi.advanceTimersByTime(0);
  expect(changed).toHaveBeenCalledTimes(1);
  for (let count = 0; count < 50; count += 1) send('jobs.progress');
  vi.advanceTimersByTime(900);
  expect(changed).toHaveBeenCalledTimes(1);
  vi.advanceTimersByTime(100);
  expect(changed).toHaveBeenCalledTimes(2);
  send('jobs.changed');
  end();
  vi.advanceTimersByTime(5000);
  expect(changed).toHaveBeenCalledTimes(2);
  expect(stop).toHaveBeenCalledOnce();
});

it('shares one connection in a browser, and goes on after the last event when it breaks', async () => {
  vi.useFakeTimers();
  const text =
    'id: 5\nevent: jobs.changed\ndata: {"id":"j"}\n\nid: 6\nevent: jobsother.x\ndata: {}\n\n';
  const asked = vi
    .fn<typeof fetch>()
    .mockResolvedValueOnce(new Response(stream(text)))
    .mockResolvedValueOnce(new Response(stream(`id: 9\nevent: ${MISSED}\ndata: {}\n\n`)))
    .mockImplementation(() => new Promise(() => undefined));
  vi.stubGlobal('fetch', asked);
  const jobs = vi.fn();
  const sources = vi.fn();
  const stops = [listen(['jobs'], jobs), listen(['sources'], sources)];
  await vi.advanceTimersByTimeAsync(0);
  expect(jobs.mock.calls).toEqual([[{ topic: 'jobs.changed', data: { id: 'j' } }]]);
  expect(sources).not.toHaveBeenCalled();
  await vi.advanceTimersByTimeAsync(1000);
  expect(asked.mock.calls[1]?.[1]?.headers).toEqual({ 'Last-Event-ID': '6' });
  expect(jobs).toHaveBeenLastCalledWith({ topic: MISSED, data: {} });
  expect(sources).toHaveBeenCalledOnce();
  for (const stop of stops) stop();
  await vi.advanceTimersByTimeAsync(3000);
  expect(asked.mock.calls[0]?.[1]?.signal?.aborted).toBe(true);
});
