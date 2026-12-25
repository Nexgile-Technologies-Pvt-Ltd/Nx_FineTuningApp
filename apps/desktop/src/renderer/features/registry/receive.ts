/** Sends an export to the engine. It answers with what is in it, and imports nothing yet. */
import { type Schemas, unwrap } from '@nexgile/api-client';
import type { FileHandle, NxBridge } from '../../../preload/contract';
import { engine } from '../../app/engine';
import { readProblem } from './save';

export type Received = Schemas['ReceivedView'];

const PATH = '/api/v1/registry/imports';

/** The desktop app reads the file from disk itself. In a browser this is missing. */
function desktop(): NxBridge | null {
  const bridge = window.nx as Partial<NxBridge> | undefined;
  return bridge?.api && bridge.files ? (bridge as NxBridge) : null;
}

/** The chooser of the operating system. Undefined in a browser, which has its own. */
export function systemChooser(): (() => Promise<(() => Promise<Received>) | null>) | undefined {
  const bridge = desktop();
  if (!bridge) return undefined;
  return async () => {
    const [handle] = await bridge.files.choose({
      kind: 'file',
      title: 'Choose an export',
      filters: [{ name: 'Export', extensions: ['zip'] }],
    });
    return handle ? () => sendHandle(bridge, handle) : null;
  };
}

/** A file that was dropped on the window, or chosen in a browser. */
export async function sendFile(file: File): Promise<Received> {
  const bridge = desktop();
  const [handle] = bridge ? await bridge.files.fromDrop([file]) : [];
  if (bridge && handle) return sendHandle(bridge, handle);
  return unwrap(
    engine.POST(PATH, {
      body: {},
      bodySerializer: () => {
        const form = new FormData();
        form.append('file', file);
        return form;
      },
    }),
  );
}

async function sendHandle(bridge: NxBridge, handle: FileHandle): Promise<Received> {
  try {
    const answer = await bridge.api.upload({
      path: PATH,
      files: [{ field: 'file', handle: handle.id }],
    });
    if (!answer.ok) throw readProblem(answer.body);
    return JSON.parse(new TextDecoder().decode(answer.body)) as Received;
  } finally {
    await bridge.files.release([handle.id]);
  }
}
