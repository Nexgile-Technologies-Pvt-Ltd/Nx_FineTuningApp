// @vitest-environment node
import { mkdtempSync, readdirSync, writeFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import path from 'node:path';
import { describe, expect, it } from 'vitest';

import {
  DEFAULT_SIZE,
  loadWindowState,
  placeWindow,
  saveWindowState,
  type Bounds,
} from './window-state';

const main: Bounds = { x: 0, y: 25, width: 1920, height: 1055 };
const right: Bounds = { x: 1920, y: 0, width: 2560, height: 1400 };

function isInside(inner: Bounds, outer: Bounds): boolean {
  return (
    inner.x >= outer.x &&
    inner.y >= outer.y &&
    inner.x + inner.width <= outer.x + outer.width &&
    inner.y + inner.height <= outer.y + outer.height
  );
}

describe('where the window opens', () => {
  it('opens in the middle of the main screen the first time', () => {
    const place = placeWindow(null, [main, right]);
    expect(place).toMatchObject(DEFAULT_SIZE);
    expect(isInside(place, main)).toBe(true);
  });

  it('opens where it was', () => {
    const saved = { x: 2200, y: 100, width: 1300, height: 900 };
    expect(placeWindow(saved, [main, right])).toEqual(saved);
  });

  it('opens on the main screen when its screen no longer exists', () => {
    const saved = { x: 2200, y: 100, width: 1300, height: 900 };
    const place = placeWindow(saved, [main]);
    expect(isInside(place, main)).toBe(true);
    expect(place).toMatchObject({ width: 1300, height: 900 });
  });

  it('comes back when only its lower part is on a screen, because the title bar is out of reach', () => {
    const above = { x: 200, y: -500, width: 1300, height: 900 };
    expect(isInside(placeWindow(above, [main]), main)).toBe(true);
  });

  it('shrinks to a smaller screen', () => {
    const small: Bounds = { x: 0, y: 0, width: 1280, height: 680 };
    expect(placeWindow({ x: 100, y: 100, width: 2400, height: 1300 }, [small])).toEqual(small);
  });

  it('works with screens left of and above the main one', () => {
    const left: Bounds = { x: -1920, y: -200, width: 1920, height: 1080 };
    const saved = { x: -1800, y: -150, width: 1200, height: 800 };
    expect(placeWindow(saved, [main, left])).toEqual(saved);
  });

  it('opens somewhere even without any screen', () => {
    expect(placeWindow(null, [])).toMatchObject(DEFAULT_SIZE);
  });
});

describe('the saved place', () => {
  const folder = mkdtempSync(path.join(tmpdir(), 'nx wïndow '));

  it('survives a restart', () => {
    const file = path.join(folder, 'window.json');
    const state = { bounds: { x: 1, y: 2, width: 1300, height: 800 }, maximized: true };
    saveWindowState(file, state);
    expect(loadWindowState(file)).toEqual(state);
    expect(readdirSync(folder)).toEqual(['window.json']);
  });

  it.each([
    '',
    '{',
    'null',
    '[]',
    '{"bounds":{"x":"1"}}',
    '{"bounds":{"x":0,"y":0,"width":-5,"height":1}}',
  ])('ignores a damaged file: %j', (content) => {
    const file = path.join(folder, 'damaged.json');
    writeFileSync(file, content);
    expect(loadWindowState(file)).toBeNull();
  });

  it('does not fail when the folder is gone', () => {
    const file = path.join(folder, 'missing', 'window.json');
    expect(loadWindowState(file)).toBeNull();
    expect(() =>
      saveWindowState(file, { bounds: { x: 0, y: 0, width: 1, height: 1 }, maximized: false }),
    ).not.toThrow();
  });
});
