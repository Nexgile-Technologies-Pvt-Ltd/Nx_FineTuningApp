/** Hands a chosen file to the engine. In the app it is read from its place, whatever its size. */
import { unwrap } from '@nexgile/api-client';
import type { NxBridge } from '../../../../preload/contract';
import { engine } from '../../../app/engine';
import type { UsageFile } from './text';

const FILTERS = [{ name: 'Token use', extensions: ['csv', 'tsv', 'txt', 'jsonl', 'ndjson'] }];
export const ENDINGS = ['.csv', '.tsv', '.txt', '.jsonl', '.ndjson'];

function desktop(): NxBridge | null {
  const bridge = window.nx as Partial<NxBridge> | undefined;
  return bridge?.api && bridge.files ? (bridge as NxBridge) : null;
}

/** Opens the chooser of the operating system. Undefined in a browser, which has its own. */
export function systemChooser(): (() => Promise<UsageFile | null>) | undefined {
  const bridge = desktop();
  if (!bridge) return undefined;
  return async () => {
    const [handle] = await bridge.files.choose({
      kind: 'file',
      title: 'Choose a file with token use',
      filters: FILTERS,
    });
    return handle ? openHandle(bridge, handle.id) : null;
  };
}

/** A file that was dropped, or chosen in a browser. */
export async function openFile(file: File): Promise<UsageFile> {
  const bridge = desktop();
  if (bridge) {
    const [handle] = await bridge.files.fromDrop([file]);
    if (handle) return openHandle(bridge, handle.id);
  }
  return unwrap(
    engine.PUT('/api/v1/fit/usage/files/content', {
      params: { query: { name: file.name } },
      // The type says `string` for bytes. The body goes out as it is.
      body: file as unknown as string,
      bodySerializer: (body) => body,
      headers: { 'Content-Type': 'application/octet-stream' },
    }),
  );
}

async function openHandle(bridge: NxBridge, id: string): Promise<UsageFile> {
  try {
    // The main process puts the real path in this place. The window never learns it.
    const path = { $handle: id } as unknown as string;
    return await unwrap(engine.POST('/api/v1/fit/usage/files', { body: { path } }));
  } finally {
    await bridge.files.release([id]);
  }
}
