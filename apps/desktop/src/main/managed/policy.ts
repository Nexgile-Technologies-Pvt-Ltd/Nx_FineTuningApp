/**
 * Every setting that an organisation can lock, and what counts when its value is not valid: always the choice
 * that connects to less and sends nothing away. A mistake in the policy never keeps the app from starting.
 * The guide for administrators is `apps/desktop/build/organisation/README.md`.
 */
import path from 'node:path';

import type { ManagedName, ManagedSetting, UpdateMode } from '../../preload/contract';
import { checkUpdateAddress } from '../updates/source';
import type { PolicyText } from './reader';

export interface PolicyValues {
  UpdateMode: UpdateMode;
  /** The HTTPS address of a folder, or empty for none. */
  UpdateAddress: string;
  UpdateDelayDays: number;
  /** In lower case: `nx.example.com`, `nx.example.com:8443` or `*.example.com`. */
  AllowedHosts: readonly string[];
  ModelStore: string;
  /** Without a path. */
  TeamServer: string;
  /** With `{user}` and `{computer}`. Empty for none. */
  BackupFolder: string;
}

export interface Policy {
  /** What is missing is up to the user. */
  values: Partial<PolicyValues>;
  /** For the screens. */
  settings: ManagedSetting[];
  /** For the log. They name the setting and never its value. */
  notes: string[];
}

class Invalid extends Error {}

interface Rule<T> {
  /** `leaveOut` tells about a part of the value that does not count. The rest does. */
  read(value: unknown, platform: NodeJS.Platform, leaveOut: (reason: string) => void): T;
  safe: T;
}

const text = (value: unknown): string => {
  if (typeof value !== 'string') throw new Invalid('it has to be a text');
  if (value.length > 2000) throw new Invalid('it is too long');
  return value.trim();
};

const address = (value: unknown): string => {
  const checked = checkUpdateAddress(text(value));
  if (checked === null) {
    throw new Invalid('it has to be an https:// address without a name, a password or a query');
  }
  return checked;
};

const MODES: readonly unknown[] = ['automatic', 'ask', 'off'] satisfies UpdateMode[];
const MAX_DAYS = 365;
const SAFE_DAYS = 30;
/** The list goes to the engine in a variable, and Windows gives all variables 32,767 characters. */
const MAX_HOSTS = 10_000;

const RULES: { [K in ManagedName]: Rule<PolicyValues[K]> } = {
  UpdateMode: {
    read: (value) => {
      if (MODES.includes(value)) return value as UpdateMode;
      throw new Invalid('it has to be automatic, ask or off');
    },
    safe: 'off',
  },
  UpdateAddress: { read: address, safe: '' },
  UpdateDelayDays: {
    read: (value) => {
      if (Number.isInteger(value) && (value as number) >= 0 && (value as number) <= MAX_DAYS) {
        return value as number;
      }
      throw new Invalid(`it has to be a whole number from 0 to ${MAX_DAYS}`);
    },
    safe: SAFE_DAYS,
  },
  AllowedHosts: {
    read: (value, _platform, leaveOut) => {
      if (!Array.isArray(value)) throw new Invalid('it has to be a list');
      if (value.join().length > MAX_HOSTS) throw new Invalid('the list is too long');
      return value.flatMap((entry, index) => {
        const host = hostIn(entry);
        if (host === null) leaveOut(`entry ${index + 1} is no host`);
        return host ?? [];
      });
    },
    safe: [],
  },
  ModelStore: { read: address, safe: '' },
  TeamServer: {
    read: (value) => {
      const checked = address(value);
      return checked === '' ? '' : new URL(checked).origin;
    },
    safe: '',
  },
  BackupFolder: { read: backupFolder, safe: '' },
};
const NAMES = Object.keys(RULES) as ManagedName[];

/** `name`, `name:port` or `*.name`, or null. IPv6 needs a name, because its colons look like a port. */
function hostIn(entry: unknown): string | null {
  const found = /^(\*\.)?([^\s:/?#@\\[\]*%]+)(?::(\d{1,5}))?$/.exec(
    typeof entry === 'string' ? entry.trim() : '',
  );
  const [, star = '', name = '', port] = found ?? [];
  const url = `https://${name}`;
  if (name === '' || !URL.canParse(url) || (port && (+port < 1 || +port > 65_535))) return null;
  return `${star}${new URL(url).hostname.replace(/\.$/, '')}${port ? `:${+port}` : ''}`;
}

function backupFolder(value: unknown, platform: NodeJS.Platform): string {
  const folder = text(value);
  if (folder === '') return '';
  const onWindows = platform === 'win32';
  // `\folder` is a place on whatever disk is the current one.
  const isWhole = onWindows
    ? /^([a-z]:[\\/]|[\\/]{2}[^\\/]+[\\/]+[^\\/])/i.test(folder)
    : path.posix.isAbsolute(folder);
  if (!isWhole) throw new Invalid('it has to be a whole path');
  if (onWindows && /%[^%\\/]+%/.test(folder)) {
    throw new Invalid('it has a variable such as %USERNAME%, and only {user} and {computer} work');
  }
  if (/[{}]/.test(folder.replaceAll('{user}', '').replaceAll('{computer}', ''))) {
    throw new Invalid('only {user} and {computer} may stand in brackets');
  }
  return folder;
}

export function checkPolicy(said: PolicyText, platform: NodeJS.Platform): Policy {
  const policy: Policy = { values: {}, settings: [], notes: [] };
  const take = <K extends ManagedName>(name: K, value: PolicyValues[K], isValid: boolean): void => {
    policy.values[name] = value;
    policy.settings.push({ name, value, isValid });
  };
  if (said.kind !== 'values') {
    policy.notes.push(
      `The settings of the organisation cannot be read (${said.reason}). Each one gets its safe value.`,
    );
    for (const name of NAMES) take(name, RULES[name].safe, false);
    return policy;
  }
  for (const name of NAMES) {
    if (!Object.hasOwn(said.values, name)) continue;
    let isValid = true;
    const wrong = (reason: string, what: string): void => {
      isValid = false;
      policy.notes.push(`The organisation has set ${name}, but ${reason}. ${what}`);
    };
    let value: PolicyValues[typeof name];
    try {
      const leaveOut = (reason: string): void => wrong(reason, 'It is left out.');
      value = RULES[name].read(said.values[name], platform, leaveOut);
    } catch (error) {
      if (!(error instanceof Invalid)) throw error;
      wrong(error.message, 'The safe value counts.');
      value = RULES[name].safe;
    }
    take(name, value, isValid);
  }
  const known = new Set<string>(NAMES);
  for (const name of Object.keys(said.values)) {
    // macOS adds some of its own, such as PayloadUUID.
    if (known.has(name) || name.startsWith('Payload')) continue;
    const shown = name.replaceAll(/[^\w .-]/g, '?').slice(0, 60);
    policy.notes.push(`The organisation has set ${shown}, which this version does not know.`);
  }
  return policy;
}
