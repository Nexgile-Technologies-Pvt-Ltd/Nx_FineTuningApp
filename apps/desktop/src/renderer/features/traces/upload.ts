/** Sends a file with traces to the engine, in the desktop app and in a browser. */
import { EngineError, type Problem, unwrap } from '@nexgile/api-client';
import type { ApiResponse, FileHandle, NxBridge } from '../../../preload/contract';
import { engine } from '../../app/engine';
import type { ImportFile } from './requests';

/** The desktop app reads files from disk itself. In a browser this is missing. */
function desktop(): NxBridge | null {
  const bridge = window.nx as Partial<NxBridge> | undefined;
  return bridge?.api && bridge.files ? (bridge as NxBridge) : null;
}

function read(answer: ApiResponse): ImportFile {
  let body: unknown;
  try {
    body = JSON.parse(new TextDecoder().decode(answer.body));
  } catch {
    body = {
      type: 'about:blank',
      title: 'Something went wrong',
      status: answer.status,
      code: 'unreadable_answer',
      detail: 'The engine gave an answer that the app cannot read.',
      next_step: 'Choose the file again.',
    };
    throw new EngineError(body as Problem);
  }
  if (!answer.ok) throw new EngineError(body as Problem);
  return body as ImportFile;
}

async function sendHandle(
  bridge: NxBridge,
  agentId: string,
  handle: FileHandle,
): Promise<ImportFile> {
  try {
    return read(
      await bridge.api.upload({
        path: `/api/v1/traces/agents/${agentId}/files`,
        files: [{ field: 'file', handle: handle.id }],
      }),
    );
  } finally {
    await bridge.files.release([handle.id]);
  }
}

/**
 * Opens the chooser of the operating system. Undefined in a browser, which has its own.
 * Resolves to null when the person cancels.
 */
export function systemChooser():
  | ((agentId: string) => Promise<(() => Promise<ImportFile>) | null>)
  | undefined {
  const bridge = desktop();
  if (!bridge) return undefined;
  return async (agentId) => {
    const [handle] = await bridge.files.choose({
      kind: 'file',
      multiple: false,
      title: 'Choose a file with traces',
    });
    return handle ? () => sendHandle(bridge, agentId, handle) : null;
  };
}

/** Sends a file that was dropped, or chosen in the browser. */
export async function sendFile(agentId: string, file: File): Promise<ImportFile> {
  const bridge = desktop();
  if (bridge) {
    const [handle] = await bridge.files.fromDrop([file]);
    if (handle) return sendHandle(bridge, agentId, handle);
  }
  return unwrap(
    engine.POST('/api/v1/traces/agents/{agent_id}/files', {
      params: { path: { agent_id: agentId }, query: { name: file.name } },
      // The type says `string` for bytes. The body goes out as it is.
      body: file as unknown as string,
      bodySerializer: (body) => body as string,
      headers: { 'Content-Type': 'application/octet-stream' },
    }),
  );
}
