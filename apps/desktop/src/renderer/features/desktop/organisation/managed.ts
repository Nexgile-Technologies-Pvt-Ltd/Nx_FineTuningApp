/** What the organisation has set on this computer, for the screens that have one of these settings. */
import type {
  ManagedName,
  ManagedSetting,
  NxBridge,
  OrganisationState,
} from '../../../../preload/contract';
import { partOf, useLive } from '../live';

const organisation = (): NxBridge['organisation'] | null => partOf('organisation');

export const useOrganisation = (): OrganisationState | null => useLive(organisation);

/** Null when the user decides. The app itself refuses a change, whatever a screen shows. */
export function useManaged(): <K extends ManagedName>(name: K) => ManagedSetting | null {
  const state = useOrganisation();
  return (name) => state?.settings.find((one) => one.name === name) ?? null;
}

const days = (count: number): string => `${count} ${count === 1 ? 'day' : 'days'}`;
const or = (none: string) => (value: ManagedSetting['value']) => String(value) || none;

const MODES: Record<string, string> = {
  automatic: 'The app installs them by itself',
  ask: 'The app tells you, and waits',
  off: 'Your organisation brings them. The app does not look for any',
};
const SHOWN_HOSTS = 30;

const WORDS: Record<
  ManagedName,
  { label: string; say: (value: ManagedSetting['value']) => string }
> = {
  UpdateMode: { label: 'New versions', say: (value) => MODES[String(value)] ?? String(value) },
  UpdateAddress: { label: 'Update address', say: or('None') },
  UpdateDelayDays: {
    label: 'Wait before a new version is installed',
    say: (value) => (value === 0 ? 'No wait' : days(Number(value))),
  },
  AllowedHosts: {
    label: 'The app connects only to',
    say: (value) => {
      const hosts = Array.isArray(value) ? value : [];
      const more = hosts.length - SHOWN_HOSTS;
      if (hosts.length === 0) return 'No other computer';
      return hosts.slice(0, SHOWN_HOSTS).join(', ') + (more > 0 ? ` and ${more} more` : '');
    },
  },
  ModelStore: { label: 'Base models come from', say: or('Nowhere. Only from files') },
  TeamServer: { label: 'Team server', say: or('None') },
  BackupFolder: { label: 'Backups go to', say: or('No place, so there are none') },
};

export const labelOf = ({ name }: ManagedSetting): string => WORDS[name].label;
export const textOf = ({ name, value }: ManagedSetting): string => WORDS[name].say(value);
