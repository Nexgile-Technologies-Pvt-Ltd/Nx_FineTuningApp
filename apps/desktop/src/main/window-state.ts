/**
 * Remembers the size and place of the window.
 *
 * Electron has its own `windowStatePersistence`, but its documentation marks it as
 * experimental, and Electron's security checklist says to avoid experimental features.
 */
import { readFileSync, renameSync, writeFileSync } from 'node:fs';

export interface Bounds {
  x: number;
  y: number;
  width: number;
  height: number;
}

export interface WindowState {
  bounds: Bounds;
  maximized: boolean;
}

export const MIN_SIZE = { width: 1024, height: 640 };
export const DEFAULT_SIZE = { width: 1360, height: 880 };

/** How much of the window must be on a screen, so that the user can grab its title bar. */
const GRAB = { width: 120, height: 40 };

function centred(area: Bounds, wanted: { width: number; height: number }): Bounds {
  const width = Math.min(wanted.width, area.width);
  const height = Math.min(wanted.height, area.height);
  return {
    x: Math.round(area.x + (area.width - width) / 2),
    y: Math.round(area.y + (area.height - height) / 2),
    width,
    height,
  };
}

function overlap(a: Bounds, b: Bounds): { width: number; height: number } {
  return {
    width: Math.min(a.x + a.width, b.x + b.width) - Math.max(a.x, b.x),
    height: Math.min(a.y + a.height, b.y + b.height) - Math.max(a.y, b.y),
  };
}

/**
 * Where the window should be, given the screens that exist now.
 *
 * `workAreas` are the usable parts of the screens, without the menu bar or task bar.
 * The first one is the main screen.
 */
export function placeWindow(saved: Bounds | null, workAreas: readonly Bounds[]): Bounds {
  const main = workAreas[0];
  if (!main) return { x: 0, y: 0, ...DEFAULT_SIZE };
  if (!saved) return centred(main, DEFAULT_SIZE);

  const titleBar = { ...saved, height: GRAB.height };
  let best: { area: Bounds; size: number } | null = null;
  for (const area of workAreas) {
    const shared = overlap(titleBar, area);
    if (shared.width >= GRAB.width && shared.height >= GRAB.height / 2) {
      const size = shared.width * shared.height;
      if (!best || size > best.size) best = { area, size };
    }
  }
  // The screen it was on is gone, so it opens in the middle of the main one.
  if (!best) return centred(main, saved);

  const { area } = best;
  const width = Math.min(saved.width, area.width);
  const height = Math.min(saved.height, area.height);
  return {
    x: Math.min(Math.max(saved.x, area.x), area.x + area.width - width),
    y: Math.min(Math.max(saved.y, area.y), area.y + area.height - height),
    width,
    height,
  };
}

function isBounds(value: unknown): value is Bounds {
  if (typeof value !== 'object' || value === null) return false;
  const { x, y, width, height } = value as Record<string, unknown>;
  return (
    [x, y, width, height].every((n) => typeof n === 'number' && Number.isSafeInteger(n)) &&
    (width as number) > 0 &&
    (height as number) > 0
  );
}

/** A missing or damaged file is not an error: the window opens at its default place. */
export function loadWindowState(file: string): WindowState | null {
  try {
    const value = JSON.parse(readFileSync(file, 'utf8')) as Partial<WindowState> | null;
    if (!value || !isBounds(value.bounds)) return null;
    return { bounds: value.bounds, maximized: value.maximized === true };
  } catch {
    return null;
  }
}

export function saveWindowState(file: string, state: WindowState): void {
  try {
    writeFileSync(`${file}.new`, JSON.stringify(state));
    renameSync(`${file}.new`, file);
  } catch {
    // The place of the window is not worth an error message.
  }
}
