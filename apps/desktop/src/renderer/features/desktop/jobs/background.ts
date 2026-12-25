/** The app's own settings and memory for work without a window. A browser has none of it. */
import type { NxBridge } from '../../../../preload/contract';

export const background = (): NxBridge['background'] | null =>
  (window.nx as Partial<NxBridge> | undefined)?.background ?? null;
