/**
 * What the organisation has set on this computer, for as long as the app runs. It is read once at the start,
 * and never written into the settings of the user, so their own values come back when it is gone.
 *
 * It guides the app. It is no protection from a user who changes the app or uses another one: what must not
 * leave the computer belongs behind the firewall of the organisation too.
 */
import os from 'node:os';
import path from 'node:path';

import type { OrganisationState } from '../../preload/contract';
import { fitsEverySystem } from '../backup/places';
import { checkPolicy, type Policy, type PolicyValues } from './policy';
import type { PolicyText } from './reader';

const LOOK_EVERY = 10 * 60 * 1000;
/** Linux lets an administrator replace an app that runs, and reading a file there costs nothing. */
const LOOK_EVERY_ON_LINUX = 60 * 1000;

export interface OrganisationParts {
  platform: NodeJS.Platform;
  read(): Promise<PolicyText>;
  /** Whether there was a policy at the last start. It counts when nobody can tell now. */
  wasSet: { get(): boolean; set(value: boolean): void };
  changed(state: OrganisationState): void;
  /** Whether the files of the app are those of another version now. */
  isReplaced(): boolean;
  /** Milliseconds between two looks, for a test. */
  every?: number | undefined;
  note(text: string): void;
}

export class Organisation {
  private isChanged = false;
  private isReplaced = false;
  private timer: NodeJS.Timeout | undefined;

  private constructor(
    private readonly parts: OrganisationParts,
    private readonly policy: Policy,
  ) {}

  /** `first` is the first `read()`, which may have begun before the rest of the app was ready. */
  static async begin(parts: OrganisationParts, first = parts.read()): Promise<Organisation> {
    let said = await first;
    if (said.kind === 'failed') {
      parts.note(`Whether an organisation has set something cannot be read (${said.reason}).`);
      // Without the reader, the engine does not start either. An update has to stay possible then, unless we know
      // that somebody else decides about it.
      said = parts.wasSet.get()
        ? { kind: 'unreadable', reason: said.reason }
        : { kind: 'values', values: {} };
    }
    const policy = checkPolicy(said, parts.platform);
    const isSet = policy.settings.length > 0;
    if (isSet !== parts.wasSet.get()) parts.wasSet.set(isSet);
    if (isSet) {
      parts.note(`The organisation has set ${policy.settings.map(({ name }) => name).join(', ')}.`);
    }
    for (const note of policy.notes) parts.note(note);
    return new Organisation(parts, policy);
  }

  get values(): Partial<PolicyValues> {
    return this.policy.values;
  }

  state(): OrganisationState {
    const { isChanged, isReplaced } = this;
    return { settings: this.policy.settings, isChanged, isReplaced };
  }

  start(): void {
    const every = this.parts.platform === 'linux' ? LOOK_EVERY_ON_LINUX : LOOK_EVERY;
    this.timer = setInterval(() => void this.look(), this.parts.every ?? every);
    this.timer.unref();
  }

  close(): void {
    clearInterval(this.timer);
  }

  /** Whether the next start brings something else. */
  async look(): Promise<void> {
    if (!this.isReplaced && this.parts.isReplaced()) {
      this.isReplaced = true;
      this.parts.note('Another version was installed over this one while it runs.');
      this.parts.changed(this.state());
    }
    const said = await this.parts.read();
    if (said.kind === 'failed') return;
    const next = checkPolicy(said, this.parts.platform);
    const isChanged = JSON.stringify(next.settings) !== JSON.stringify(this.policy.settings);
    if (isChanged === this.isChanged) return;
    this.isChanged = isChanged;
    this.parts.note(
      isChanged
        ? 'The organisation has changed its settings. They count from the next start.'
        : 'The settings of the organisation are again what they were at the start.',
    );
    this.parts.changed(this.state());
  }

  /** For the engine, which reads it with `engine/nx_engine/modules/desktop/managed.py`. */
  engineVariables(): Record<string, string> {
    const { AllowedHosts, ModelStore, TeamServer, UpdateAddress } = this.values;
    const said = {
      allowed_hosts: AllowedHosts ?? null,
      model_store: ModelStore ?? null,
      team_server: TeamServer ?? null,
      update_address: UpdateAddress ?? null,
    };
    const isSet = Object.values(said).some((value) => value !== null);
    return isSet ? { NX_MANAGED_SETTINGS: JSON.stringify(said) } : {};
  }
}

export interface BackupPlace {
  /** The organisation has to have this one, for example a folder on a server. */
  base: string;
  /** The folder for this user or computer in it, which the app makes. */
  folder: string;
}

/** Puts the names of the user and the computer into the path. Null when the organisation has set no place. */
export function backupPlace(
  folder: string,
  platform = process.platform,
  who = { user: os.userInfo().username, computer: os.hostname() },
): BackupPlace | null {
  if (folder === '') return null;
  const { normalize } = platform === 'win32' ? path.win32 : path.posix;
  // The name of a Mac can have a slash, and no name may lead out of the folder.
  const fits = (name: string, other: string): string => {
    const clean = name.replaceAll(/[<>:"/\\|?*]/g, '-').replace(/[. ]+$/, '');
    return fitsEverySystem(clean) ? clean : other;
  };
  // Everything before the first folder whose name differs.
  const before = /^[^{]*[\\/](?=[^\\/]*\{)/.exec(folder)?.[0] ?? folder;
  return {
    base: normalize(before),
    folder: normalize(
      folder
        .replaceAll('{user}', () => fits(who.user, 'user'))
        .replaceAll('{computer}', () => fits(who.computer, 'computer')),
    ),
  };
}
