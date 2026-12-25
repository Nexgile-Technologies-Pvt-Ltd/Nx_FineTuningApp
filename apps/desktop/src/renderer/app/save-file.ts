/** Saves something that a screen has made itself, such as the picture of a chart. */
import { downloadFile } from '@nexgile/ui/charts';

export async function saveFile(name: string, content: Blob): Promise<boolean> {
  // The window of the app has no downloads (`session-lock.ts`). An ordinary browser has.
  const files = window.nx?.files;
  if (!files?.write) return downloadFile(name, content);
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
