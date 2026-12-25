/** What the screens about versions ask the app. */
import type { NxBridge, UpdateState } from '../../../../preload/contract';
import { partOf, useLive } from '../live';

export type Updates = NxBridge['updates'];

export const updates = (): Updates | null => partOf('updates');

export const useUpdates = (): UpdateState | null => useLive(updates);
