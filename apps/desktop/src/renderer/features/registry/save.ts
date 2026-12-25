/** Saves what the engine writes as a file, where the person chooses. */
import type { NxBridge } from '../../../preload/contract';
import { toProblem } from '@nexgile/ui';

/** Resolves to false when the person cancels. Throws the engine's problem. */
export async function saveFile(
  path: string,
  query: Record<string, string>,
  suggestedName: string,
): Promise<boolean> {
  const bridge = window.nx as Partial<NxBridge> | undefined;
  if (bridge?.files && bridge.api) {
    const target = await bridge.files.chooseSave({ suggestedName });
    if (!target) return false;
    try {
      const answer = await bridge.api.download({ path, query, to: target.id });
      if (!answer.ok) throw toProblem(JSON.parse(new TextDecoder().decode(answer.body)));
    } finally {
      await bridge.files.release([target.id]);
    }
    return true;
  }
  // In a browser (`nx dev --web`) the download folder of the browser is the place.
  const link = document.createElement('a');
  link.href = `${path}?${new URLSearchParams(query)}`;
  link.download = suggestedName;
  link.click();
  return true;
}
