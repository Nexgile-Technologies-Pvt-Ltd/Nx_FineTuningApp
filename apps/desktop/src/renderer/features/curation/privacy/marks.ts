/**
 * Positions in a text. The engine counts characters (code points), and the browser
 * counts UTF-16 units, so an emoji is one for the engine and two for the browser.
 */
import type { Schemas } from '@nexgile/api-client';

export type Mark = Schemas['PrivacyMark'];

export function lengthOf(text: string): number {
  let count = 0;
  for (const _ of text) count += 1;
  return count;
}

/** A selection without the spaces around it, or null when nothing is left. */
export function markFrom(text: string, from: number, to: number, type: string): Mark | null {
  let [start, end] = from < to ? [from, to] : [to, from];
  while (start < end && /\s/.test(text[start] ?? '')) start += 1;
  while (end > start && /\s/.test(text[end - 1] ?? '')) end -= 1;
  if (start === end) return null;
  const before = lengthOf(text.slice(0, start));
  return { start: before, end: before + lengthOf(text.slice(start, end)), type };
}

/** Adds a mark. It takes the place of every mark that it touches. */
export function withMark(marks: readonly Mark[], added: Mark): Mark[] {
  return [...marks.filter((it) => it.end <= added.start || it.start >= added.end), added].sort(
    (a, b) => a.start - b.start,
  );
}

/** A mark for each place where `value` stands as a whole word. */
export function marksOfValue(text: string, value: string, type: string): Mark[] {
  const wanted = value.trim();
  const found: Mark[] = [];
  if (wanted === '') return found;
  const letter = /[\p{L}\p{N}]/u;
  for (let at = text.indexOf(wanted); at >= 0; at = text.indexOf(wanted, at + wanted.length)) {
    const end = at + wanted.length;
    const inWord =
      (letter.test(text[at - 1] ?? '') && letter.test(wanted[0] ?? '')) ||
      (letter.test(text[end] ?? '') && letter.test(wanted.at(-1) ?? ''));
    const mark = inWord ? null : markFrom(text, at, end, type);
    if (mark) found.push(mark);
  }
  return found;
}

export interface Piece {
  text: string;
  mark: Mark | null;
}

/** The text in pieces, so that each mark can be drawn. */
export function pieces(text: string, marks: readonly Mark[]): Piece[] {
  const chars = [...text];
  const parts: Piece[] = [];
  let position = 0;
  for (const mark of marks) {
    const start = Math.max(position, mark.start);
    if (start > position) parts.push({ text: chars.slice(position, start).join(''), mark: null });
    if (mark.end > start) parts.push({ text: chars.slice(start, mark.end).join(''), mark });
    position = Math.max(position, mark.end);
  }
  if (position < chars.length) parts.push({ text: chars.slice(position).join(''), mark: null });
  return parts;
}

export function markedText(text: string, mark: Mark): string {
  return [...text].slice(mark.start, mark.end).join('');
}
