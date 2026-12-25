/** What the screens about backups ask the app. */
import { formatBytes } from '@nexgile/ui';
import type { BackupModel, BackupState, NxBridge } from '../../../../preload/contract';
import { partOf, useLive } from '../live';

export type Backups = NxBridge['backups'];

export const backups = (): Backups | null => partOf('backups');

/** Null also in a version that cannot make backups yet. */
export function useBackups(): BackupState | null {
  const state = useLive(backups);
  return state?.available ? state : null;
}

export const FILTERS = [{ name: 'Backups of Nx FineTuningApp', extensions: ['nxbackup'] }];

export const totalOf = (models: readonly BackupModel[]): string =>
  formatBytes(models.reduce((sum, { bytes }) => sum + bytes, 0));
