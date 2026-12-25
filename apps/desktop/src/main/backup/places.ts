/** Where a file of a backup belongs, by its name in the backup. */
import { DamagedBackup } from './seal';

export const DATABASE = 'workspace.db';
export const WORKSPACE_FILE = 'workspace.json';
export const KEY_FILE = 'workspace-key.json';

/**
 * Not needed on another computer, or in the backup in another way. Whatever a module puts into
 * the folder later is taken without a change here. `serving` holds models in another format,
 * which the app makes again from the weights. `team-servers` has copies of pages of a server.
 */
const LEFT_OUT = new Set([
  DATABASE,
  `${DATABASE}-journal`,
  `${DATABASE}-wal`,
  `${DATABASE}-shm`,
  `${DATABASE}.new`,
  WORKSPACE_FILE,
  KEY_FILE,
  'workspace.lock',
  'workspace.open',
  'temp',
  'backups',
  'damaged',
  'logs',
  'serving',
  'team-servers',
]);
/** What Finder and Explorer leave behind. */
const FROM_THE_SYSTEM = new Set(['.DS_Store', 'Thumbs.db', 'desktop.ini']);

const WORKSPACE = 'workspace';
const MODELS = 'models';

export type Place =
  | { kind: 'database' }
  | { kind: 'workspace'; parts: string[] }
  | { kind: 'model'; model: string; revision: string; parts: string[] };

export const isLeftOut = (name: string, atTheTop: boolean): boolean =>
  (atTheTop && LEFT_OUT.has(name)) || FROM_THE_SYSTEM.has(name) || name.endsWith('.part');

/** Windows gives some names another meaning, and a backup has to fit every system. */
const DEVICE = /^(con|prn|aux|nul|com\d|lpt\d)(\.|$)/i;

/** Whether each of the three systems can have a file or folder with this name. */
export function fitsEverySystem(name: string): boolean {
  const characters = [...name].every((char) => char >= ' ' && !'<>:"/\\|?*'.includes(char));
  return characters && name !== '' && !/[. ]$/.test(name) && !DEVICE.test(name);
}

export function nameOf(place: Place): string {
  if (place.kind === 'database') return DATABASE;
  if (place.kind === 'workspace') return [WORKSPACE, ...place.parts].join('/');
  return [MODELS, place.model, place.revision, ...place.parts].join('/');
}

/**
 * The names come from a file that anybody may have made. None leads out of the new folder, or
 * takes the place of a file that the app writes itself.
 */
export function placeOf(name: string): Place {
  if (name === DATABASE) return { kind: 'database' };
  const [kind, ...parts] = name.split('/');
  if (name.length <= 2000 && parts.every(fitsEverySystem)) {
    if (kind === WORKSPACE && parts[0] && !isLeftOut(parts[0], true)) {
      return { kind: WORKSPACE, parts };
    }
    const [model, revision, ...rest] = parts;
    if (kind === MODELS && model && revision && rest[0]) {
      if (rest.join('/') === 'model.json' || (rest[0] === 'files' && rest[1])) {
        return { kind: 'model', model, revision, parts: rest };
      }
    }
  }
  throw new DamagedBackup();
}
