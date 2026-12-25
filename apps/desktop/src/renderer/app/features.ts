/** Finds each module's `features/<module>/feature.tsx`. There is no shared list to edit. */
import type { Feature } from './feature';

const files = import.meta.glob<{ default: Feature }>('../features/*/feature.tsx', { eager: true });

export const allFeatures: readonly Feature[] = Object.values(files).map((file) => file.default);
