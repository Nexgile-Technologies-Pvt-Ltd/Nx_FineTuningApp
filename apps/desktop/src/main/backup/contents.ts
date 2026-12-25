/** Packs a workspace into a backup, and puts it back into a new folder. */
import { mkdir, open, readdir, writeFile } from 'node:fs/promises';
import path from 'node:path';

import { ArchiveWriter, readArchive } from './archive';
import { IncomingModels, type KeptModel } from './models';
import {
  DATABASE,
  fitsEverySystem,
  isLeftOut,
  KEY_FILE,
  nameOf,
  type Place,
  placeOf,
} from './places';
import { DamagedBackup, type OpenBackup, type Sealer } from './seal';

/** The first thing in a backup. */
export interface About {
  /** The version of the app that made it. */
  app: string;
  madeAt: string;
  workspace: { name: string; createdAt: string };
  /** Opens the database on a computer that has never seen this workspace. */
  key: {
    /** Made for this backup alone. */
    recovery: string;
    /** `workspace-key.json` that fits it. */
    file: string;
    /** The one of the workspace. It takes its place back as soon as the workspace is open. */
    own: string;
  };
  /** Base models that are not inside. */
  leftOut: LeftOut[];
}
export type LeftOut = Pick<KeptModel, 'name' | 'bytes' | 'canLoadAgain'>;

export interface Source {
  /** The folder of the workspace. */
  folder: string;
  /** The copy of the database that the engine has just made. */
  database: string;
  models: readonly KeptModel[];
}

export interface PackedFile {
  name: string;
  file: string;
  bytes: number;
}

/** A file whose name does not fit every system, so another computer could not take it. */
export class UnfitName extends Error {}

export async function filesOf({ folder, database, models }: Source): Promise<PackedFile[]> {
  const files: PackedFile[] = [];
  const add = async (file: string, place: Place): Promise<void> => {
    const handle = await open(file, 'r').catch(nullIfGone);
    if (!handle) return;
    const { size } = await handle.stat().finally(() => handle.close());
    files.push({ name: nameOf(place), file, bytes: size });
  };
  const walk = async (at: string, parts: string[], place: (parts: string[]) => Place) => {
    const entries = (await readdir(at, { withFileTypes: true }).catch(nullIfGone)) ?? [];
    for (const entry of entries) {
      const inner = [...parts, entry.name];
      const file = path.join(at, entry.name);
      // A link leads out of the workspace, so what is behind it is not part of it.
      if (isLeftOut(entry.name, parts.length === 0) || entry.isSymbolicLink()) continue;
      if (!fitsEverySystem(entry.name)) throw new UnfitName(file);
      if (entry.isDirectory()) await walk(file, inner, place);
      else if (entry.isFile()) await add(file, place(inner));
    }
  };
  const copy = await open(database, 'r');
  const { size } = await copy.stat().finally(() => copy.close());
  files.push({ name: DATABASE, file: database, bytes: size });
  await walk(folder, [], (parts) => ({ kind: 'workspace', parts }));
  for (const { model, revision, folder: at } of models) {
    await walk(at, [], (parts) => ({ kind: 'model', model, revision, parts }));
  }
  return files;
}

export async function pack(
  sealer: Sealer,
  about: About,
  files: readonly PackedFile[],
  copied: (bytes: number) => void,
): Promise<void> {
  const archive = new ArchiveWriter<About>(sealer);
  await archive.start(about);
  for (const { name, file } of files) {
    // Meanwhile the app may have removed a file that nothing needs any more.
    const handle = await open(file, 'r').catch(name === DATABASE ? undefined : nullIfGone);
    if (handle) await archive.add(name, handle, copied).finally(() => handle.close());
  }
  await archive.finish();
}

export interface Checked {
  about: About;
  bytes: number;
}

/** Reads all of it and writes nothing. Whatever is damaged is found here. */
export async function check(
  backup: OpenBackup,
  signal: AbortSignal,
  done: (bytes: number) => void,
): Promise<Checked> {
  let bytes = 0;
  let hasDatabase = false;
  const about = await readArchive<About>(backup.read(signal, done), async (name, parts) => {
    hasDatabase ||= placeOf(name).kind === 'database';
    for await (const part of parts) bytes += part.length;
  });
  if (!hasDatabase || !isAbout(about)) throw new DamagedBackup();
  return { about, bytes };
}

export interface Target {
  /** A new folder. */
  folder: string;
  /** The folder of the base models of this computer. */
  models: string;
  workspaceId: string;
}

/** Writes all files but `workspace.json`, without which the app does not take the folder for a workspace. */
export async function unpack(
  backup: OpenBackup,
  target: Target,
  signal: AbortSignal,
  done: (bytes: number) => void,
): Promise<void> {
  const models = new IncomingModels(target.models, target.workspaceId);
  try {
    const about = await readArchive<About>(backup.read(signal, done), async (name, parts) => {
      const file = await fileFor(placeOf(name), target, models);
      if (file) await write(file, parts);
    });
    await writeFile(path.join(target.folder, KEY_FILE), about.key.file, { flush: true });
    await models.finish();
  } catch (error) {
    await models.drop();
    throw error;
  }
}

async function fileFor(
  place: Place,
  target: Target,
  models: IncomingModels,
): Promise<string | null> {
  if (place.kind === 'database') return path.join(target.folder, DATABASE);
  if (place.kind === 'workspace') return path.join(target.folder, ...place.parts);
  return models.fileFor(place.model, place.revision, place.parts);
}

async function write(file: string, parts: AsyncIterable<Buffer>): Promise<void> {
  await mkdir(path.dirname(file), { recursive: true });
  // Never over a file that is there.
  const handle = await open(file, 'wx');
  try {
    for await (const part of parts) await handle.appendFile(part);
    if (path.basename(file) === DATABASE) await handle.sync();
  } finally {
    await handle.close();
  }
}

/** The password was right, so the app wrote this. It may still be another version of it. */
function isAbout(about: About): boolean {
  const texts = [
    about.app,
    about.madeAt,
    about.workspace?.name,
    about.workspace?.createdAt,
    about.key?.recovery,
    about.key?.file,
    about.key?.own,
  ];
  return texts.every((text) => typeof text === 'string') && Array.isArray(about.leftOut);
}

function nullIfGone(error: NodeJS.ErrnoException): null {
  if (error.code === 'ENOENT') return null;
  throw error;
}
