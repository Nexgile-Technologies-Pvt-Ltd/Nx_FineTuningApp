/** The settings of the updates: what the organisation has set, and for the rest what the user has chosen. */
import type { UpdateSettings } from '../../preload/contract';
import type { PolicyValues } from './policy';

export interface OwnSettings {
  /** Null until the user has changed something. */
  get(): UpdateSettings | null;
  set(settings: UpdateSettings): void;
}

export function managedUpdates(
  managed: Partial<PolicyValues>,
  own: OwnSettings,
  usual: UpdateSettings,
): { get(): UpdateSettings; set(settings: UpdateSettings): void } {
  const { UpdateMode: mode, UpdateAddress: address, UpdateDelayDays: delayDays } = managed;
  const locked: Partial<UpdateSettings> = {
    ...(mode === undefined ? {} : { mode }),
    ...(address === undefined ? {} : { address }),
    ...(delayDays === undefined ? {} : { delayDays }),
  };
  const mine = (): UpdateSettings => own.get() ?? usual;
  return {
    get: () => ({ ...mine(), ...locked }),
    // What is locked keeps the value of the user, who gets it back when the organisation lets go.
    set: (settings) => {
      const before = mine();
      const kept = Object.keys(locked).map((name) => [name, before[name as keyof UpdateSettings]]);
      own.set({ ...settings, ...Object.fromEntries(kept) });
    },
  };
}
