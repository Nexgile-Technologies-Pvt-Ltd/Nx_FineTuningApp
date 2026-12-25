/**
 * Shows alerts about live models while no window is open, which is when the checks at night run.
 *
 * With a window, the screens do it. Both ask the engine which alerts nobody has shown yet, and say when they did, so
 * each one is shown once.
 */
import type { Schemas } from '@nexgile/api-client';

import type { NotificationRequest } from '../preload/contract';
import { EventStream } from './engine/events';
import type { EngineLink } from './engine/link';
import type { JobClient } from './jobs/watcher';
import { count, short } from './jobs/words';
import { APP_NAME } from './folders';

type Alert = Schemas['WatchAlert'];

const ALERTS = '/api/v1/monitoring/alerts';
/** More than this many at once become one note. */
const MOST = 3;

export class LiveAlerts {
  private stream: EventStream | null = null;
  private looking = false;
  private again = false;

  constructor(
    private readonly link: EngineLink,
    private readonly client: JobClient,
    private readonly parts: {
      hasWindow(): boolean;
      /** Returns false when the system shows no notifications. */
      notify(request: NotificationRequest): Promise<boolean>;
    },
  ) {}

  start(): void {
    this.link.onState(({ status }) => {
      if (status === 'ready') void this.look();
    });
    this.stream = new EventStream(
      this.link,
      { topics: ['monitoring.alert'] },
      { onEvents: () => void this.look(), onState: () => {} },
    );
  }

  close(): void {
    this.stream?.close();
  }

  /** Call it also when the window closes: an alert may have come in its last moment. */
  async look(): Promise<void> {
    this.again = true;
    if (this.looking) return;
    this.looking = true;
    try {
      while (this.again) {
        this.again = false;
        await this.showNew();
      }
    } finally {
      this.looking = false;
    }
  }

  private async showNew(): Promise<void> {
    if (this.parts.hasWindow() || !this.link.address()) return;
    const answer = await this.client.request({ path: `${ALERTS}/not-shown` });
    // 404 while this version has no monitoring.
    if (!answer.ok) return;
    const alerts = JSON.parse(new TextDecoder().decode(answer.body)) as Alert[];
    if (alerts.length === 0 || this.parts.hasWindow()) return;
    const groups = alerts.length > MOST ? [alerts] : alerts.map((alert) => [alert]);
    const shown: string[] = [];
    for (const group of groups)
      if (await this.parts.notify(noteOf(group))) shown.push(...group.map((alert) => alert.id));
    if (shown.length === 0) return;
    await this.client.request({
      method: 'POST',
      path: `${ALERTS}/shown`,
      json: { alert_ids: shown },
    });
  }
}

function noteOf(alerts: readonly Alert[]): NotificationRequest {
  const [first, ...others] = alerts;
  if (!first || others.length > 0)
    return {
      title: `${count(alerts.length, 'alert')} about live models`,
      body: `Open ${APP_NAME} to see them.`,
      route: '/monitoring',
    };
  return {
    title: short(first.title, 100),
    body: short(first.detail, 300),
    route: first.line_id ? `/monitoring/lines/${first.line_id}` : '/monitoring',
  };
}
