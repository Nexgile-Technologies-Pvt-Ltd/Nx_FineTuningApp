/** Something that the app tells the screens about by itself, such as an update or a backup. */
import { useEffect, useState } from 'react';
import type { NxBridge, Unsubscribe } from '../../../preload/contract';

interface Live<T> {
  state(): Promise<T>;
  onState(listener: (state: T) => void): Unsubscribe;
}

/** A part of the app. Null in a browser (`nx dev --web`), which has none of it. */
export const partOf = <
  K extends 'updates' | 'backups' | 'diagnostics' | 'servers' | 'organisation',
>(
  name: K,
): NxBridge[K] | null => (window.nx as Partial<NxBridge> | undefined)?.[name] ?? null;

/** Null until the app has answered, and always in a browser. */
export function useLive<T>(find: () => Live<T> | null): T | null {
  const [state, setState] = useState<T | null>(null);
  // biome-ignore lint/correctness/useExhaustiveDependencies: the app does not change its parts.
  useEffect(() => {
    const part = find();
    if (!part) return;
    let left = false;
    void part.state().then((first) => {
      if (!left) setState((newer) => newer ?? first);
    });
    const stop = part.onState(setState);
    return () => {
      left = true;
      stop();
    };
  }, []);
  return state;
}
