/**
 * Live events from the engine to the window, as server-sent events.
 *
 * A lost connection is made again with the last event id, so that the engine can replay
 * what was missed. An event that arrives twice is dropped here.
 */
import http from 'node:http';

import type { EngineEvent, EventFilter, EventStreamState } from '../../preload/contract';
import type { EngineLink } from './link';

export const EVENTS_PATH = '/api/v1/core/events';

const RETRY_DELAYS = [250, 500, 1000, 2000, 5000];
/** Events that arrive within this time travel to the window in one message. */
const GROUP_FOR = 50;
const MAX_GROUP = 500;

export interface ServerSentEvent {
  id: string | null;
  event: string;
  data: string;
}

/** Reads the format of https://html.spec.whatwg.org/multipage/server-sent-events.html */
export function createEventParser(
  onEvent: (event: ServerSentEvent) => void,
): (chunk: Buffer) => void {
  const decoder = new TextDecoder('utf-8');
  let rest = '';
  let id: string | null = null;
  let name = '';
  let data: string[] = [];

  const line = (text: string): void => {
    if (text === '') {
      if (data.length > 0)
        onEvent({ id, event: name === '' ? 'message' : name, data: data.join('\n') });
      name = '';
      data = [];
      return;
    }
    if (text.startsWith(':')) return;
    const colon = text.indexOf(':');
    const field = colon === -1 ? text : text.slice(0, colon);
    const value = colon === -1 ? '' : text.slice(colon + 1).replace(/^ /, '');
    if (field === 'data') data.push(value);
    else if (field === 'event') name = value;
    else if (field === 'id' && !value.includes('\0')) id = value;
  };

  return (chunk) => {
    rest += decoder.decode(chunk, { stream: true });
    // A "\r" at the end may be the first half of "\r\n", so it waits for the next chunk.
    const usable = rest.endsWith('\r') ? rest.length - 1 : rest.length;
    const lines = rest.slice(0, usable).split(/\r\n|\n|\r/);
    rest = (lines.pop() ?? '') + rest.slice(usable);
    for (const text of lines) line(text);
  };
}

export function matchesTopic(topic: string, wanted: readonly string[] | undefined): boolean {
  if (!wanted || wanted.length === 0) return true;
  return wanted.some((prefix) => topic === prefix || topic.startsWith(`${prefix}.`));
}

const agent = new http.Agent({ keepAlive: false });

export interface StreamListener {
  onEvents(events: EngineEvent[]): void;
  onState(state: EventStreamState): void;
}

export interface StreamPlace {
  path?: string;
  headers?: Record<string, string>;
}

/** One subscription of one screen. */
export class EventStream {
  private lastEventId: string | null;
  private request: http.ClientRequest | null = null;
  private retry: NodeJS.Timeout | null = null;
  private flushTimer: NodeJS.Timeout | null = null;
  private group: EngineEvent[] = [];
  private attempt = 0;
  private closed = false;
  private readonly stopWatching: () => void;

  constructor(
    private readonly link: EngineLink,
    private readonly filter: EventFilter,
    private readonly listener: StreamListener,
    /** Where the events come from, when not from the engine itself. */
    private readonly place: StreamPlace = {},
  ) {
    this.lastEventId = filter.lastEventId ?? null;
    this.stopWatching = link.onState((state) => {
      if (state.status !== 'ready') return;
      // A new engine process: connect at once instead of waiting for the next try.
      this.attempt = 0;
      this.connect();
    });
    this.connect();
  }

  close(): void {
    this.closed = true;
    this.stopWatching();
    this.disconnect();
    if (this.flushTimer) clearTimeout(this.flushTimer);
  }

  private disconnect(): void {
    if (this.retry) clearTimeout(this.retry);
    this.retry = null;
    this.request?.destroy();
    this.request = null;
  }

  private connect(): void {
    if (this.closed) return;
    this.disconnect();
    const address = this.link.address();
    // `onState` calls back when the engine is ready.
    if (!address) return;

    const topics = this.filter.topics ?? [];
    const query = topics.length > 0 ? `?topics=${encodeURIComponent(topics.join(','))}` : '';
    const request = http.request({
      agent,
      host: '127.0.0.1',
      port: address.port,
      path: (this.place.path ?? EVENTS_PATH) + query,
      headers: {
        ...this.place.headers,
        accept: 'text/event-stream',
        authorization: `Bearer ${address.token}`,
        ...(this.lastEventId === null ? {} : { 'last-event-id': this.lastEventId }),
      },
    });
    this.request = request;
    const lost = (): void => {
      if (this.request === request) this.reconnectLater();
    };
    request.on('error', lost);
    request.on('response', (response) => {
      if (response.statusCode !== 200) {
        response.resume();
        lost();
        return;
      }
      this.attempt = 0;
      this.listener.onState('open');
      const parse = createEventParser((event) => this.receive(event));
      response.on('data', parse);
      response.on('error', lost);
      response.on('close', lost);
    });
    request.end();
  }

  private reconnectLater(): void {
    if (this.closed) return;
    this.request = null;
    this.flush();
    this.listener.onState('reconnecting');
    const delay = RETRY_DELAYS[Math.min(this.attempt, RETRY_DELAYS.length - 1)];
    this.attempt += 1;
    this.retry = setTimeout(() => this.connect(), delay);
  }

  private receive(event: ServerSentEvent): void {
    if (event.id === null || event.id === this.lastEventId) return;
    this.lastEventId = event.id;
    if (!matchesTopic(event.event, this.filter.topics)) return;
    let data: unknown;
    try {
      data = JSON.parse(event.data);
    } catch {
      data = event.data;
    }
    this.group.push({ id: event.id, topic: event.event, data });
    if (this.group.length >= MAX_GROUP) this.flush();
    else this.flushTimer ??= setTimeout(() => this.flush(), GROUP_FOR);
  }

  private flush(): void {
    if (this.flushTimer) clearTimeout(this.flushTimer);
    this.flushTimer = null;
    if (this.group.length === 0 || this.closed) return;
    const events = this.group;
    this.group = [];
    this.listener.onEvents(events);
  }
}
