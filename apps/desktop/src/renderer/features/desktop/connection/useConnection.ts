import { type Schemas, unwrap } from '@nexgile/api-client';
import { type Loadable, useRequest } from '@nexgile/ui';
import { useSyncExternalStore } from 'react';
import { engine } from '../../../app/engine';

export type Connection = Schemas['ConnectionView'];

/** `chosen`: the user or the company set the app to work offline. */
export type State = 'online' | 'offline' | 'chosen';

function listen(change: () => void): () => void {
  window.addEventListener('online', change);
  window.addEventListener('offline', change);
  return () => {
    window.removeEventListener('online', change);
    window.removeEventListener('offline', change);
  };
}

/**
 * What the system says. The app does not test it with a connection of its own, because it
 * contacts nobody without permission (NFR-7). "Online" only means that there is a network.
 */
export const useHasNetwork = (): boolean =>
  useSyncExternalStore(
    listen,
    () => navigator.onLine,
    () => true,
  );

interface Details {
  chosenOffline: boolean;
  /** The last connections, newest first. */
  last: readonly Connection[];
}

const NOTHING: Details = { chosenOffline: false, last: [] };

/** From the module `security`, which may be switched off. */
export function useConnectionDetails(hasSecurity: boolean): Loadable<Details> {
  return useRequest(
    async (signal) => {
      if (!hasSecurity) return NOTHING;
      const [settings, last] = await Promise.all([
        unwrap(engine.GET('/api/v1/security/network-settings', { signal })),
        unwrap(
          engine.GET('/api/v1/security/connections', { params: { query: { limit: 200 } }, signal }),
        ),
      ]);
      return { chosenOffline: settings.offline, last: last.items };
    },
    [hasSecurity],
  );
}

export function stateOf(hasNetwork: boolean, chosenOffline: boolean): State {
  if (chosenOffline) return 'chosen';
  return hasNetwork ? 'online' : 'offline';
}

export interface Trouble {
  purpose: Connection['purpose'];
  host: string;
  /** `blocked`: there is a network, but the address does not answer. `refused`: not allowed in the app. */
  kind: 'blocked' | 'refused';
}

/** The addresses whose last connection did not work although the computer has a network. */
export function troubles(state: State, last: readonly Connection[]): Trouble[] {
  if (state !== 'online') return [];
  const seen = new Set<string>();
  const found: Trouble[] = [];
  for (const { purpose, host, state: result } of last) {
    const key = `${purpose} ${host}`;
    if (seen.has(key) || result === 'open') continue;
    seen.add(key);
    if (result === 'failed') found.push({ purpose, host, kind: 'blocked' });
    if (result === 'refused') found.push({ purpose, host, kind: 'refused' });
  }
  return found;
}
