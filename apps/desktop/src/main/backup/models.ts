/**
 * The base models of this computer. All its workspaces share them, so they are not in the folder of
 * a workspace. The catalogue of the engine keeps each in `models/<model>/<revision>/`,
 * with `model.json` beside its files (`engine/nx_engine/modules/catalogue/weights/shelf.py`).
 */
import { readdir, readFile, rename, rm, stat, writeFile } from 'node:fs/promises';
import path from 'node:path';

const FORMAT = 1;
const RECORD = 'model.json';

export interface KeptModel {
  model: string;
  revision: string;
  folder: string;
  name: string;
  bytes: number;
  /** False when it did not come from a repository, so the app cannot load it again. */
  canLoadAgain: boolean;
}

interface ModelRecord {
  format: number;
  name: string;
  came_from: string;
  workspaces: string[];
  files: Record<string, { size: number }>;
}

/** The models that this workspace has used. */
export async function modelsOf(folder: string, workspaceId: string): Promise<KeptModel[]> {
  const found: KeptModel[] = [];
  for (const model of await foldersIn(folder)) {
    for (const revision of await foldersIn(path.join(folder, model))) {
      const place = path.join(folder, model, revision);
      const record = await readRecord(place);
      if (!record?.workspaces.includes(workspaceId)) continue;
      found.push({
        model,
        revision,
        folder: place,
        name: record.name,
        bytes: Object.values(record.files).reduce((sum, { size }) => sum + size, 0),
        canLoadAgain: record.came_from.includes('/'),
      });
    }
  }
  return found;
}

/** Puts the models of a backup beside those that are here. */
export class IncomingModels {
  /** The folder where the model grows, by its own folder. Null when the model is here already. */
  private readonly drafts = new Map<string, string | null>();

  constructor(
    private readonly folder: string,
    private readonly workspaceId: string,
  ) {}

  /** Where to write the file. Null when nobody needs it. */
  async fileFor(model: string, revision: string, parts: string[]): Promise<string | null> {
    const place = path.join(this.folder, model, revision);
    let draft = this.drafts.get(place);
    if (draft === undefined) {
      const isHere = await stat(place).then(
        () => true,
        () => false,
      );
      // The catalogue leaves folders alone that have no record, and this one gets it last.
      draft = isHere ? null : `${place}.${this.workspaceId.slice(-12)}.part`;
      this.drafts.set(place, draft);
    }
    return draft && path.join(draft, ...parts);
  }

  async finish(): Promise<void> {
    for (const [place, draft] of this.drafts) {
      if (!draft) continue;
      const record = await readRecord(draft);
      if (record) {
        // The catalogue reads every byte again before the first use, because the times differ.
        const mine = { ...record, workspaces: [this.workspaceId] };
        await writeFile(path.join(draft, RECORD), JSON.stringify(mine), { flush: true });
        await rename(draft, place).catch(() => undefined);
      }
    }
    await this.drop();
  }

  /** Removes what did not become a model. */
  async drop(): Promise<void> {
    for (const draft of this.drafts.values()) {
      if (draft) await rm(draft, { recursive: true, force: true, maxRetries: 5 });
    }
  }
}

async function foldersIn(folder: string): Promise<string[]> {
  const entries = await readdir(folder, { withFileTypes: true }).catch(() => []);
  return entries
    .filter((entry) => entry.isDirectory() && !entry.name.endsWith('.part'))
    .map(({ name }) => name);
}

/** Null for what this version does not know. Such a model has to be loaded again. */
async function readRecord(place: string): Promise<ModelRecord | null> {
  try {
    const record = JSON.parse(await readFile(path.join(place, RECORD), 'utf8')) as ModelRecord;
    const { format, name, came_from, workspaces, files } = record;
    const fits =
      format === FORMAT &&
      typeof name === 'string' &&
      typeof came_from === 'string' &&
      Array.isArray(workspaces) &&
      Object.values(files).every(({ size }) => Number.isSafeInteger(size));
    return fits ? record : null;
  } catch {
    return null;
  }
}
