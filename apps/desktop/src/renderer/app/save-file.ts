/** Saves something that a screen has made itself, such as the picture of a chart. */
import { downloadFile } from '@nexgile/ui/charts';
import type { NxBridge } from '../../preload/contract';

/** Asked for on epic #3. `session-lock.ts` stops the downloads of a browser. */
type Files = NxBridge['files'] & {
  write?: (id: string, content: Uint8Array) => Promise<void>;
};

export async function saveFile(name: string, content: Blob): Promise<boolean> {
  const files: Files | undefined = window.nx?.files;
  if (!files) return downloadFile(name, content);
  if (!files.write) {
    throw {
      status: 501,
      code: 'app.cannot_save_file',
      detail: 'This version of the app cannot save charts as files yet.',
      next_step: 'Choose “Show as table” to read and copy the numbers.',
    };
  }
  const extension = name.split('.').pop() ?? '';
  const target = await files.chooseSave({
    suggestedName: name,
    filters: [{ name: extension.toUpperCase(), extensions: [extension] }],
  });
  if (!target) return false;
  try {
    await files.write(target.id, new Uint8Array(await content.arrayBuffer()));
  } finally {
    await files.release([target.id]);
  }
  return true;
}
