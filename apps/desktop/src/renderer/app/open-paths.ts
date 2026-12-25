/** Which screens this version of the app has. A module that is switched off has none. */
import { createContext, useCallback, useContext } from 'react';

export const OpenPathsContext = createContext<ReadonlySet<string>>(new Set());

/**
 * Finds the first of these paths that has a screen, or null. Use it before you
 * link to a screen of another module:
 *
 *   const firstOpen = useFirstOpenPath();
 *   const path = firstOpen('/serving', '/serving/endpoints');
 */
export function useFirstOpenPath(): (...paths: readonly string[]) => string | null {
  const open = useContext(OpenPathsContext);
  return useCallback((...paths) => paths.find((path) => open.has(path)) ?? null, [open]);
}
