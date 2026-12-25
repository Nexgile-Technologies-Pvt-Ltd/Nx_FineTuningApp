/**
 * Says on every screen that a live version needs attention, and lets the operating
 * system say it once. When the alerts cannot be read, it says that too.
 */
import { type Schemas, unwrap } from '@nexgile/api-client';
import { announce, Icon, plural, useRequest } from '@nexgile/ui';
import { useEffect } from 'react';
import { Link } from 'react-router';
import { engine } from '../../app/engine';
import { listenCalmly } from '../../app/live';
import { alertPath } from './words';

type Alert = Schemas['WatchAlert'];

/** In case that an event was lost, or that the clockwork of the engine stopped. */
const LOOK_ANYWAY = 5 * 60_000;
/** More than these at once are one note. */
const NOTES = 3;

export function AlertBell() {
  const state = useRequest(async (signal) => {
    const [alerts, watches] = await Promise.all([
      unwrap(engine.GET('/api/v1/monitoring/alerts', { signal })),
      unwrap(engine.GET('/api/v1/monitoring/lines', { signal })),
    ]);
    return { alerts: alerts.length, stopped: watches.some((it) => it.state === 'overdue') };
  }, []);
  const { reload } = state;
  useEffect(() => {
    const look = () => {
      reload();
      void tellTheComputer();
    };
    void tellTheComputer();
    const stop = listenCalmly(['monitoring.alert'], look);
    const timer = setInterval(look, LOOK_ANYWAY);
    return () => {
      stop();
      clearInterval(timer);
    };
  }, [reload]);

  const words = wordsFor(state);
  useEffect(() => {
    if (words) announce(words);
  }, [words]);
  if (!words) return null;
  return (
    <Link to="/monitoring" className="monitoring-bell">
      <Icon name="stateBad" />
      <span>{words}</span>
    </Link>
  );
}

type State = ReturnType<typeof useRequest<{ alerts: number; stopped: boolean }>>;

function wordsFor(state: State): string | null {
  if (state.status === 'error' || (state.status === 'ready' && state.problem)) {
    return 'Live checks cannot be read';
  }
  if (state.status !== 'ready') return null;
  if (state.data.alerts > 0) return plural(state.data.alerts, 'alert', 'alerts');
  return state.data.stopped ? 'Live checks have stopped' : null;
}

let telling = false;

/** Shows each alert once, also when it came up while the app was closed. */
export async function tellTheComputer(): Promise<void> {
  const notes = window.nx?.notifications;
  if (!notes || telling) return;
  telling = true;
  try {
    const alerts = await unwrap(engine.GET('/api/v1/monitoring/alerts/not-shown'));
    const shown: string[] = [];
    if (alerts.length > NOTES) {
      const title = `${alerts.length} alerts about live models`;
      const body = alerts.map((it) => it.title).join('\n');
      if (await notes.show({ title, body: short(body, 1000), route: '/monitoring' })) {
        shown.push(...alerts.map((it) => it.id));
      }
    } else {
      for (const alert of alerts) if (await notes.show(note(alert))) shown.push(alert.id);
    }
    if (shown.length > 0) {
      await unwrap(engine.POST('/api/v1/monitoring/alerts/shown', { body: { alert_ids: shown } }));
    }
  } catch {
    // The alert stays "not shown", so the next look tries it again. The top bar shows it anyway.
  } finally {
    telling = false;
  }
}

const note = (alert: Alert) => ({
  title: short(alert.title, 200),
  body: short(alert.detail, 500),
  route: alertPath(alert),
});

const short = (text: string, most: number) =>
  text.length > most ? `${text.slice(0, most - 1)}…` : text;
