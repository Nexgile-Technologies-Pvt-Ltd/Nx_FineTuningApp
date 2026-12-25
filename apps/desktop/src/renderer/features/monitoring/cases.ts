/** The words for test cases that rest on changed documents (MON-7). */
import type { Schemas } from '@nexgile/api-client';
import type { Tone } from '@nexgile/ui';

export type Suggestion = Schemas['CaseSuggestion'];
export type CaseWatch = Schemas['CaseWatch'];
export type Decision = NonNullable<Suggestion['decision']>;
export type PassagePair = Schemas['PassagePair'];

export const RANK: Record<Suggestion['rank'], { words: string; tone: Tone }> = {
  answer: { words: 'Probably wrong now', tone: 'bad' },
  check: { words: 'Look at it', tone: 'warn' },
  wording: { words: 'Only the wording changed', tone: 'quiet' },
};

/** What the decision did, for the list of earlier ones. A new rule has no case yet. */
export function decisionWords(suggestion: Suggestion): string {
  const isNew = suggestion.kind === 'add';
  switch (suggestion.decision) {
    case 'take':
      return isNew ? 'New case' : 'New question and answer';
    case 'remove':
      return 'Case taken out';
    case 'decline':
      return isNew ? 'Needs no case' : 'Case stays as it is';
    default:
      return '';
  }
}

export interface Piece {
  /** Where it starts in the text. */
  at: number;
  text: string;
  isMarked: boolean;
}

/** Cuts a text at the sentences to be marked. Line breaks and spaces may differ. */
export function pieces(text: string, sentences: readonly string[]): Piece[] {
  const wanted = sentences
    .map((it) => it.trim().split(/\s+/).map(escapeForPattern).join('\\s+'))
    .filter(Boolean);
  if (wanted.length === 0) return [{ at: 0, text, isMarked: false }];
  const found: Piece[] = [];
  let end = 0;
  for (const match of text.matchAll(new RegExp(wanted.join('|'), 'g'))) {
    if (match.index > end) {
      found.push({ at: end, text: text.slice(end, match.index), isMarked: false });
    }
    found.push({ at: match.index, text: match[0], isMarked: true });
    end = match.index + match[0].length;
  }
  if (end < text.length) found.push({ at: end, text: text.slice(end), isMarked: false });
  return found;
}

function escapeForPattern(word: string): string {
  return word.replace(/[\\^$.*+?()[\]{}|/-]/g, '\\$&');
}
