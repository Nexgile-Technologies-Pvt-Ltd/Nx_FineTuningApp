/** What the screens about workspaces ask the engine and the app. */
import { type Schemas, unwrap } from '@nexgile/api-client';
import type { FileHandle } from '../../../../preload/contract';
import { engine } from '../../../app/engine';

export type Workspace = Schemas['WorkspaceInfo'];
/** One whose folder was found. */
export type Known = Workspace & { id: string; name: string };

export const isKnown = (one: Workspace): one is Known => Boolean(one.id && one.name);

export const listWorkspaces = (signal: AbortSignal) =>
  unwrap(engine.GET('/api/v1/core/workspaces', { signal }));

export const openWorkspace = (id: string) =>
  unwrap(
    engine.POST('/api/v1/core/workspaces/{workspace_id}/open', {
      params: { path: { workspace_id: id } },
    }),
  );

/**
 * The place of a folder in a request. The window does not know the path, so the main
 * process puts it there. With `child` it is a folder of this name inside the chosen one.
 */
export function placeOf(folder: FileHandle, child?: string): string {
  const place = child === undefined ? { $handle: folder.id } : { $handle: folder.id, child };
  return place as unknown as string;
}

/** False in a browser (`nx dev --web`), where nobody can choose a folder. */
export const canChooseFolders = (): boolean => window.nx?.files !== undefined;

/** Null when the user cancels. */
export async function chooseFolder(title: string): Promise<FileHandle | null> {
  const [folder] = (await window.nx?.files?.choose({ kind: 'folder', title })) ?? [];
  return folder ?? null;
}
