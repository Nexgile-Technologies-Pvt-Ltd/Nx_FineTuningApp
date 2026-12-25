/**
 * Reads the battery.
 *
 * Electron knows only whether the computer runs on its battery, and on Linux not even that.
 * Chromium knows both, but only inside a page:
 * https://developer.mozilla.org/docs/Web/API/Navigator/getBattery
 * So a page of ours is asked, in a world of its own that the page itself cannot change.
 */
import type { WebContents } from 'electron';

/** Any number that no other part uses. 0 is the page itself, 999 is the preload script. */
const WORLD = 1070;
const CODE = 'navigator.getBattery().then(({ charging, level }) => ({ charging, level }))';

export interface Battery {
  /** Also true without a battery. */
  charging: boolean;
  /** From 0 to 1. */
  level: number;
}

export async function readBattery(page: WebContents | null): Promise<Battery | null> {
  if (!page || page.isDestroyed()) return null;
  try {
    const value: unknown = await page.executeJavaScriptInIsolatedWorld(WORLD, [{ code: CODE }]);
    const { charging, level } = value as Battery;
    return typeof charging === 'boolean' && level >= 0 && level <= 1 ? { charging, level } : null;
  } catch {
    return null;
  }
}
