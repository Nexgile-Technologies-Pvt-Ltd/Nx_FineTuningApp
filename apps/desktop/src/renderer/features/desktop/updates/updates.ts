/** What the screens about versions ask the app. A browser (`nx dev --web`) has none of it. */
import { useEffect, useState } from 'react';
import type { NxBridge, UpdateState } from '../../../../preload/contract';

export type Updates = NxBridge['updates'];

export const updates = (): Updates | null =>
  (window.nx as Partial<NxBridge> | undefined)?.updates ?? null;

/** Null until the app has answered, and always in a browser. */
export function useUpdates(): UpdateState | null {
  const [state, setState] = useState<UpdateState | null>(null);
  useEffect(() => {
    const bridge = updates();
    if (!bridge) return;
    let left = false;
    void bridge.state().then((first) => {
      if (!left) setState((newer) => newer ?? first);
    });
    const stop = bridge.onState(setState);
    return () => {
      left = true;
      stop();
    };
  }, []);
  return state;
}
