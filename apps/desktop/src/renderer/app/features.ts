/**
 * Finds the screen of each module. A module adds a screen with one file,
 * `features/<module>/index.tsx`, that has the screen as its default export. No shared list to edit.
 */
import type { ComponentType } from 'react';

const files = import.meta.glob<{ default: ComponentType }>('../features/*/index.tsx', {
  eager: true,
});

export const screens: ReadonlyMap<string, ComponentType> = new Map(
  Object.entries(files).map(([path, file]) => [path.split('/')[2] ?? path, file.default]),
);
