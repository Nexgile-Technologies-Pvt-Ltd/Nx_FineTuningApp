/** Sends chosen files to the engine, one request for each file, so that one bad file stops nothing. */
import { EngineError, type Problem, type Schemas, unwrap } from '@nexgile/api-client';
import { toProblem } from '@nexgile/ui';
import type { ApiResponse, FileHandle, NxBridge } from '../../../preload/contract';
import { engine } from '../../app/engine';

type Batch = Schemas['UploadBatch'];

export interface FileToSend {
  name: string;
  send: (batch: Batch) => Promise<void>;
}

export interface RefusedFile {
  name: string;
  reason: string;
}

/** The desktop app reads files from disk itself. In a browser this is missing. */
function desktop(): NxBridge | null {
  const bridge = window.nx as Partial<NxBridge> | undefined;
  return bridge?.api && bridge.files ? (bridge as NxBridge) : null;
}

/** Opens the chooser of the operating system. Undefined in a browser, which has its own. */
export function systemChooser(): (() => Promise<FileToSend[]>) | undefined {
  const bridge = desktop();
  if (!bridge) return undefined;
  return async () => {
    const handles = await bridge.files.choose({
      kind: 'file',
      multiple: true,
      title: 'Choose documents to add',
    });
    return handles.map((handle) => fromHandle(bridge, handle));
  };
}

/** Undefined in a browser, which has no way to name a folder on this computer. */
export function folderChooser(): (() => Promise<FileHandle | undefined>) | undefined {
  const bridge = desktop();
  if (!bridge) return undefined;
  return async () => {
    const [handle] = await bridge.files.choose({ kind: 'folder', title: 'Choose a folder' });
    return handle;
  };
}

/** The app forgets where a chosen file or folder is. */
export async function releaseChosen(handle: FileHandle | null) {
  if (handle) await desktop()?.files.release([handle.id]);
}

/** Files that the user dropped, or chose in the browser. */
export async function toSend(files: readonly File[]): Promise<FileToSend[]> {
  const bridge = desktop();
  if (bridge) {
    const handles = await bridge.files.fromDrop(files);
    // A picture that is dragged out of a web page has no place on the disk.
    if (handles.length === files.length) {
      return handles.map((handle) => fromHandle(bridge, handle));
    }
  }
  return files.map(fromFile);
}

function fromFile(file: File): FileToSend {
  const name = file.webkitRelativePath || file.name;
  return {
    name,
    send: async ({ source_id, batch_id }) => {
      const modified = new Date(file.lastModified);
      await unwrap(
        engine.PUT('/api/v1/sources/uploads/{source_id}/{batch_id}/file', {
          params: {
            path: { source_id, batch_id },
            query: { path: name, modified_at: modified.toISOString() },
          },
          // The type says `string` for bytes. The body goes out as it is.
          body: file as unknown as string,
          bodySerializer: (body) => body,
          headers: { 'Content-Type': 'application/octet-stream' },
        }),
      );
    },
  };
}

function fromHandle(bridge: NxBridge, handle: FileHandle): FileToSend {
  return {
    name: handle.name,
    send: async ({ source_id, batch_id }) => {
      if (handle.kind === 'folder') {
        throw new EngineError({
          type: 'about:blank',
          title: 'This is a folder',
          status: 400,
          code: 'sources.is_a_folder',
          detail: 'This is a folder.',
          next_step: 'Connect it as a source. The app then also finds new files in it.',
        });
      }
      try {
        const answer = await bridge.api.upload({
          path: `/api/v1/sources/uploads/${source_id}/${batch_id}/files`,
          files: [{ field: 'files', handle: handle.id }],
        });
        if (!answer.ok) throw new EngineError(readProblem(answer));
      } finally {
        await bridge.files.release([handle.id]);
      }
    },
  };
}

function readProblem(answer: ApiResponse): Problem {
  try {
    return JSON.parse(new TextDecoder().decode(answer.body)) as Problem;
  } catch {
    return {
      type: 'about:blank',
      title: 'Something went wrong',
      status: answer.status,
      code: 'unreadable_answer',
      detail: 'The engine gave an answer that the app cannot read.',
      next_step: 'Try again.',
    };
  }
}

export interface Sent {
  sent: number;
  refused: RefusedFile[];
}

export async function sendAll(
  projectId: string,
  files: readonly FileToSend[],
  onProgress: (done: number) => void,
): Promise<Sent> {
  const batch = await unwrap(
    engine.POST('/api/v1/sources/uploads', { body: { project_id: projectId } }),
  );
  const refused: RefusedFile[] = [];
  let done = 0;
  for (const file of files) {
    onProgress(done);
    try {
      await file.send(batch);
    } catch (error) {
      const problem = toProblem(error);
      refused.push({ name: file.name, reason: `${problem.detail} ${problem.next_step}` });
    }
    done += 1;
  }
  onProgress(done);
  const sent = files.length - refused.length;
  if (sent > 0) {
    await unwrap(
      engine.POST('/api/v1/sources/uploads/{source_id}/{batch_id}/finish', {
        params: { path: batch },
      }),
    );
  }
  return { sent, refused };
}
