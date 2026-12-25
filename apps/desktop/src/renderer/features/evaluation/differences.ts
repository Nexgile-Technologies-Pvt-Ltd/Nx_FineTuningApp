/** Finds the words in which two answers differ. */

export interface Part {
  text: string;
  /** This text is not in the other answer at this place. */
  different: boolean;
}

/**
 * The work grows with the length of both answers, so very long ones are shown without marks.
 * Words, spaces and signs count, so this is an answer of about 1,500 words.
 */
export const MOST_PIECES = 3_000;

const split = (text: string) => text.match(/\s+|[\p{L}\p{N}]+|[^\s\p{L}\p{N}]/gu) ?? [];
const same = (one: string, other: string) =>
  one === other || (one.trim() === '' && other.trim() === '');

/** The parts of `text`, with a mark on those that `other` does not have. Null when it is too long. */
export function markDifferences(text: string, other: string): readonly Part[] | null {
  const ours = split(text);
  const theirs = split(other);
  if (ours.length > MOST_PIECES || theirs.length > MOST_PIECES) return null;
  const width = theirs.length + 1;
  // How many words the rest of both texts share, from each pair of places on.
  const shared = new Uint16Array((ours.length + 1) * width);
  for (let i = ours.length - 1; i >= 0; i--) {
    for (let j = theirs.length - 1; j >= 0; j--) {
      shared[i * width + j] = same(ours[i] ?? '', theirs[j] ?? '')
        ? (shared[(i + 1) * width + j + 1] ?? 0) + 1
        : Math.max(shared[(i + 1) * width + j] ?? 0, shared[i * width + j + 1] ?? 0);
    }
  }
  const parts: Part[] = [];
  const add = (word: string, different: boolean) => {
    const last = parts.at(-1);
    // A space between two marked words belongs to the mark, so that a phrase is one mark.
    if (last && (last.different === different || (last.different && word.trim() === '')))
      last.text += word;
    else parts.push({ text: word, different });
  };
  let j = 0;
  for (let i = 0; i < ours.length; ) {
    const word = ours[i] ?? '';
    if (j < theirs.length && same(word, theirs[j] ?? '')) {
      add(word, false);
      i++;
      j++;
    } else if (
      j < theirs.length &&
      (shared[i * width + j + 1] ?? 0) >= (shared[(i + 1) * width + j] ?? 0)
    ) {
      j++;
    } else {
      add(word, word.trim() !== '');
      i++;
    }
  }
  return parts.flatMap((part) => {
    // The space after a marked phrase is not a difference.
    const end = part.different ? part.text.trimEnd().length : part.text.length;
    return end === part.text.length
      ? [part]
      : [
          { text: part.text.slice(0, end), different: true },
          { text: part.text.slice(end), different: false },
        ];
  });
}
