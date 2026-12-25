import { useEffect } from 'react';

const EVERY_MS = 1000;

/** Loads again and again while work is on its way. */
export function useReloadWhile(isRunning: boolean, reload: () => void) {
  useEffect(() => {
    if (!isRunning) return undefined;
    const timer = setInterval(reload, EVERY_MS);
    return () => clearInterval(timer);
  }, [isRunning, reload]);
}
