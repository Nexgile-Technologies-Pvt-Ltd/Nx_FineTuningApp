/** Live events of the engine, for every screen (`core.events`). */
import { useEffect, useRef } from 'react';

export interface LiveEvent {
  /** For example `jobs.changed`. */
  topic: string;
  /** IDs and numbers. Never the text of a document. */
  data: Readonly<Record<string, unknown>>;
}

/** The app was away for too long, or the connection was lost: load everything again. */
export const MISSED = 'events.missed';

type Listener = (event: LiveEvent) => void;

/**
 * Calls back for each event on these topics until the returned function is
 * called. `jobs` also stands for `jobs.changed` and `jobs.progress`. Every
 * listener also hears `MISSED`.
 */
export function listen(topics: readonly string[], onEvent: Listener): () => void {
  const bridge = window.nx?.events;
  if (bridge) {
    return bridge.subscribe({ topics: [...topics] }, ({ topic, data }) =>
      onEvent({ topic, data: isObject(data) ? data : {} }),
    );
  }
  return listenInBrowser(topics, onEvent);
}

/** At most one call in this many milliseconds, so that a busy import does not load a list 100 times. */
const PAUSE = 1000;

/** Calls `reload` soon after something happened on one of the topics. */
export function useLiveReload(topics: readonly string[], reload: () => void): void {
  const latest = useRef(reload);
  latest.current = reload;
  const key = topics.join();
  useEffect(() => {
    if (!key) return undefined;
    return listenCalmly(key.split(','), () => latest.current());
  }, [key]);
}

export function listenCalmly(topics: readonly string[], onChange: () => void): () => void {
  let timer: ReturnType<typeof setTimeout> | undefined;
  let last = 0;
  const stop = listen(topics, () => {
    if (timer !== undefined) return;
    // The first one is passed on at once. What comes soon after it is passed on together.
    timer = setTimeout(
      () => {
        timer = undefined;
        last = Date.now();
        onChange();
      },
      Math.max(0, last + PAUSE - Date.now()),
    );
  });
  return () => {
    clearTimeout(timer);
    stop();
  };
}

// --- In a browser, for `nx dev --web` ---------------------------------------------------------------

/*
 * One connection for all listeners, because a browser allows only six to one
 * address. `EventSource` cannot listen to a topic by its first part, so the
 * stream is read here.
 */
const listeners = new Set<{ topics: readonly string[]; onEvent: Listener }>();
let connection: AbortController | null = null;

function listenInBrowser(topics: readonly string[], onEvent: Listener): () => void {
  const listener = { topics, onEvent };
  listeners.add(listener);
  if (!connection) {
    connection = new AbortController();
    void read(connection.signal);
  }
  return () => {
    listeners.delete(listener);
    // A screen that follows another one listens at once, so the connection can stay.
    setTimeout(() => {
      if (listeners.size > 0) return;
      connection?.abort();
      connection = null;
    }, PAUSE);
  };
}

async function read(signal: AbortSignal): Promise<void> {
  let last: string | null = null;
  while (!signal.aborted) {
    try {
      const answer = await fetch('/api/v1/core/events', {
        signal,
        ...(last ? { headers: { 'Last-Event-ID': last } } : {}),
      });
      if (answer.ok && answer.body) {
        for await (const message of messages(answer.body)) {
          last = message.id ?? last;
          if (message.topic) tell(message.topic, message.data);
        }
      }
    } catch {
      // The connection is gone. It is made again below, and the engine sends what was missed.
    }
    await new Promise((resolve) => setTimeout(resolve, PAUSE));
  }
}

function tell(topic: string, text: string): void {
  let data: unknown;
  try {
    data = JSON.parse(text);
  } catch {
    return;
  }
  for (const listener of listeners) {
    const wanted = listener.topics.some((name) => topic === name || topic.startsWith(`${name}.`));
    if (wanted || topic === MISSED) listener.onEvent({ topic, data: isObject(data) ? data : {} });
  }
}

interface Message {
  id: string | null;
  topic: string;
  data: string;
}

/** Reads server-sent events: https://html.spec.whatwg.org/multipage/server-sent-events.html */
export async function* messages(stream: ReadableStream<Uint8Array>): AsyncGenerator<Message> {
  const reader = stream.getReader();
  const decoder = new TextDecoder();
  let rest = '';
  try {
    for (;;) {
      const { done, value } = await reader.read();
      if (done) return;
      const parts = (rest + decoder.decode(value, { stream: true })).split('\n\n');
      rest = parts.pop() ?? '';
      for (const part of parts) {
        const message: Message = { id: null, topic: '', data: '' };
        for (const line of part.split('\n')) {
          const [, name, text = ''] = /^(\w+): ?(.*)$/.exec(line) ?? [];
          if (name === 'id') message.id = text;
          else if (name === 'event') message.topic = text;
          else if (name === 'data') message.data += text;
        }
        yield message;
      }
    }
  } finally {
    await reader.cancel().catch(() => undefined);
  }
}

function isObject(value: unknown): value is Record<string, unknown> {
  return typeof value === 'object' && value !== null;
}
