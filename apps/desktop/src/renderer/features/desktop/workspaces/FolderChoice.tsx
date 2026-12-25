/** A folder for a workspace, checked before anything is written there. */
import { type Schemas, unwrap } from '@nexgile/api-client';
import { Button, ErrorState, formatBytes, type Loadable, useRequest } from '@nexgile/ui';
import { useEffect, useState } from 'react';
import type { FileHandle } from '../../../../preload/contract';
import { engine } from '../../../app/engine';
import { chooseFolder, placeOf } from './requests';

export interface FolderCheck {
  folder: FileHandle | null;
  setFolder: (folder: FileHandle | null) => void;
  /** Null until a folder is chosen. */
  state: Loadable<Schemas['FolderCheck'] | null>;
  /** Why the workspace cannot go there, or null. */
  blocked: string | null;
}

/** `child` is the name of the new folder that the workspace gets inside the chosen one. */
export function useFolderCheck(child: string): FolderCheck {
  const [folder, setFolder] = useState<FileHandle | null>(null);
  const [name, setName] = useState(child);
  useEffect(() => {
    const timer = setTimeout(() => setName(child), 300);
    return () => clearTimeout(timer);
  }, [child]);
  const state = useRequest(
    async (signal) =>
      folder &&
      (await unwrap(
        engine.POST('/api/v1/core/workspaces/check-folder', {
          body: { folder: placeOf(folder, name) },
          signal,
        }),
      )),
    [folder?.id, name],
  );
  const problem = state.status === 'ready' ? state.data?.problem : null;
  return {
    folder,
    setFolder,
    state,
    blocked:
      folder === null ? 'Choose a folder first.' : problem ? 'Choose another folder first.' : null,
  };
}

export function FolderChoice({ check, title }: { check: FolderCheck; title: string }) {
  const { folder, setFolder, state } = check;
  const result = state.status === 'ready' ? state.data : null;
  return (
    <div className="nx-stack">
      <div className="nx-row">
        <Button
          icon="folder"
          onClick={async () => {
            const chosen = await chooseFolder(title);
            if (chosen) setFolder(chosen);
          }}
        >
          {folder ? 'Choose another folder' : 'Choose a folder'}
        </Button>
        {folder && <span dir="auto">{folder.name}</span>}
      </div>
      <div aria-live="polite">
        {state.status === 'error' && <ErrorState problem={state.problem} compact />}
        {result?.problem && <ErrorState problem={result.problem} compact />}
        {result && !result.problem && (
          <p className="nx-hint">
            Goes into the new folder <span dir="ltr">{result.folder}</span>.{' '}
            {formatBytes(Number(result.free_bytes))} are free there.
          </p>
        )}
      </div>
    </div>
  );
}
