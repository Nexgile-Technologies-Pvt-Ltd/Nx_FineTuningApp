/** Files between the computer of the person and the engine, in the desktop app and in a browser. */
import { type Problem, unwrap } from '@nexgile/api-client';
import { toProblem } from '@nexgile/ui';
import type { ApiResponse, FileHandle, NxBridge } from '../../../preload/contract';
import { engine } from '../../app/engine';
import type { StoredFile } from './api';

const FILES = '/api/v1/datasets/files';

/** The desktop app reads and writes files itself. In a browser this is missing. */
function desktop(): NxBridge | null {
  const bridge = window.nx as Partial<NxBridge> | undefined;
  return bridge?.api && bridge.files ? (bridge as NxBridge) : null;
}

function readBody<T>(answer: ApiResponse): T {
  const body: unknown = JSON.parse(new TextDecoder().decode(answer.body));
  if (!answer.ok) throw toProblem(body as Problem);
  return body as T;
}

async function sendHandle(bridge: NxBridge, handle: FileHandle): Promise<StoredFile> {
  try {
    return readBody(
      await bridge.api.upload({ path: FILES, files: [{ field: 'file', handle: handle.id }] }),
    );
  } finally {
    await bridge.files.release([handle.id]);
  }
}

/**
 * Opens the chooser of the operating system. Undefined in a browser, which has its own.
 * Resolves to null when the person cancels.
 */
export function systemChooser(): (() => Promise<(() => Promise<StoredFile>) | null>) | undefined {
  const bridge = desktop();
  if (!bridge) return undefined;
  return async () => {
    const [handle] = await bridge.files.choose({
      kind: 'file',
      multiple: false,
      title: 'Choose a file with questions and answers',
    });
    return handle ? () => sendHandle(bridge, handle) : null;
  };
}

/** Sends a file that was dropped, or chosen in the browser. */
export async function sendFile(file: File): Promise<StoredFile> {
  const bridge = desktop();
  if (bridge) {
    const [handle] = await bridge.files.fromDrop([file]);
    if (handle) return sendHandle(bridge, handle);
  }
  return unwrap(
    engine.POST('/api/v1/datasets/files', {
      params: { query: { name: file.name } },
      // The type says `string` for bytes. The body goes out as it is.
      body: file as unknown as string,
      bodySerializer: (body) => body as string,
      headers: { 'Content-Type': 'application/octet-stream' },
    }),
  );
}

/** Saves an exported file where the person chooses. Resolves to false when they cancel. */
export async function saveFile(file: StoredFile): Promise<boolean> {
  const path = `/api/v1/datasets/exports/${file.digest}`;
  const bridge = desktop();
  if (bridge) {
    const target = await bridge.files.chooseSave({ suggestedName: file.name });
    if (!target) return false;
    try {
      const answer = await bridge.api.download({ path, to: target.id });
      if (!answer.ok) readBody(answer);
    } finally {
      await bridge.files.release([target.id]);
    }
    return true;
  }
  // In a browser (`nx dev --web`) the download folder of the browser is the place.
  const link = document.createElement('a');
  link.href = path;
  link.download = file.name;
  link.click();
  return true;
}
