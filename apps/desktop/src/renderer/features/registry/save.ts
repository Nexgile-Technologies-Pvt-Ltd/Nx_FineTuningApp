/** Files between the person and the engine: saved where they choose, or sent inside a request. */
import type { NxBridge } from '../../../preload/contract';
import { formatBytes, type Problem, toProblem } from '@nexgile/ui';

/** Resolves to false when the person cancels. Throws the engine's problem. */
export async function saveFile(
  path: string,
  query: Record<string, string>,
  suggestedName: string,
  /** The size of the file in bytes, when it is known. Too little space is then found first. */
  size?: number,
): Promise<boolean> {
  const bridge = window.nx as Partial<NxBridge> | undefined;
  if (bridge?.files && bridge.api) {
    const target = await bridge.files.chooseSave({ suggestedName });
    if (!target) return false;
    try {
      if (size !== undefined && target.freeBytes !== undefined && target.freeBytes < size) {
        throw noSpace(size, target.freeBytes);
      }
      const answer = await bridge.api.download({ path, query, to: target.id });
      if (!answer.ok) throw readProblem(answer.body);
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

export function readProblem(body: Uint8Array): Problem {
  try {
    return toProblem(JSON.parse(new TextDecoder().decode(body)));
  } catch {
    return toProblem(new Error('The engine gave an answer that the app cannot read.'));
  }
}

function noSpace(needed: number, free: number): Problem {
  return {
    code: 'registry.no_space',
    detail: `There is not enough space at this place. The file needs ${formatBytes(needed)}. Only ${formatBytes(free)} are free there.`,
    next_step: 'Choose another drive, or leave out the base model or the datasets.',
  };
}

/** A small file as text, for a request. Larger ones go through `receive.ts`. */
export async function base64(content: Blob): Promise<string> {
  const bytes = new Uint8Array(await content.arrayBuffer());
  let text = '';
  // `fromCharCode` takes only so many arguments at once.
  for (let start = 0; start < bytes.length; start += 0x8000) {
    text += String.fromCharCode(...bytes.subarray(start, start + 0x8000));
  }
  return btoa(text);
}
