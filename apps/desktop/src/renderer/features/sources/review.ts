/** What the screens for doubtful documents share: the calls, the words and a correction in progress. */
import { type Schemas, unwrap } from '@nexgile/api-client';
import { formatNumber, plural } from '@nexgile/ui';
import { engine } from '../../app/engine';
import type { LanguageValues } from './Languages';
import { READER_WORDS } from './readers';

export type Document = Schemas['Document'];
export type Passage = Schemas['DocumentPage']['passages'][number];
export type Review = Schemas['ReviewInfo'];
export type Kind = Schemas['DecisionKind'];
export type How = Schemas['ReadAgain'];

/** The address of the queue, with one group open. */
export function queueAddress(projectId: string, code?: string | null): string {
  const group = code ? `&code=${encodeURIComponent(code)}` : '';
  return `/sources/review?project=${encodeURIComponent(projectId)}${group}`;
}

/** The address of a document that was opened from the queue. An empty group means all of them. */
export function reviewAddress(document: Document, group: string): string {
  const project = encodeURIComponent(document.project_id);
  return `/sources/documents/${document.id}?project=${project}&queue=${encodeURIComponent(group)}`;
}

/** The next document that waits after this one, or the first one when this was the last. */
export async function nextWaiting(document: Document, group: string): Promise<Document | null> {
  for (const cursor of [document.id, null]) {
    const { items } = await unwrap(
      engine.GET('/api/v1/sources/review/documents', {
        params: {
          query: {
            project_id: document.project_id,
            limit: 1,
            ...(cursor ? { cursor } : {}),
            ...(group ? { code: group } : {}),
          },
        },
      }),
    );
    const found = items[0];
    if (found && found.id !== document.id) return found;
  }
  return null;
}

export const TIMES = [
  { value: '600', label: '10 minutes' },
  { value: '1800', label: '30 minutes' },
  { value: '7200', label: '2 hours' },
  { value: '28800', label: '8 hours' },
];

export interface HowValues extends LanguageValues {
  /** Empty for the one that its source uses. */
  reader: string;
  asPictures: boolean;
  seconds: string;
}

/** "In German, with every page read as a picture, and up to 30 minutes" */
export function howWords(how: How, names: ReadonlyMap<string, string>): string {
  const languages = how.languages.map((code) => names.get(code) ?? code).join(', ');
  const time = TIMES.find(({ value }) => value === String(how.seconds));
  return [
    how.reader ? `Reader: ${READER_WORDS[how.reader]}` : null,
    `${how.reader ? 'language' : 'Language'}: ${languages}`,
    how.force_ocr ? 'every page as a picture' : null,
    `time limit: ${time?.label ?? plural(Math.round(how.seconds / 60), 'minute', 'minutes')}`,
  ]
    .filter(Boolean)
    .join(', ');
}

// A correction that is not saved yet

export interface AddedText {
  key: number;
  page: number;
  /** The passage before it, or null for the top of the page. */
  after: string | null;
  text: string;
}

export interface Draft {
  texts: Readonly<Record<string, string>>;
  /** For tables: the new text of a cell, by "row-column". */
  cells: Readonly<Record<string, Readonly<Record<string, string>>>>;
  removed: readonly string[];
  added: readonly AddedText[];
}

export const NO_CHANGES: Draft = { texts: {}, cells: {}, removed: [], added: [] };

export function changeCount({ texts, cells, removed, added }: Draft): number {
  const passages = new Set([...Object.keys(texts), ...Object.keys(cells), ...removed]);
  return passages.size + added.filter(({ text }) => text.trim()).length;
}

export const changesWords = (count: number) =>
  count === 1 ? '1 correction' : `${formatNumber(count)} corrections`;

function without<T>(all: Readonly<Record<string, T>>, key: string): Record<string, T> {
  return Object.fromEntries(Object.entries(all).filter(([name]) => name !== key));
}

/** A text that is the same as before is not a correction. */
export function withText(draft: Draft, passage: Passage, text: string): Draft {
  const texts = without(draft.texts, passage.id);
  return {
    ...draft,
    texts: text === passage.text ? texts : { ...texts, [passage.id]: text },
  };
}

export function withCell(draft: Draft, passage: Passage, place: string, text: string): Draft {
  const [row, column] = place.split('-').map(Number);
  const before = passage.table?.cells.find((cell) => cell.row === row && cell.column === column);
  const others = without(draft.cells[passage.id] ?? {}, place);
  const cells = text === before?.text ? others : { ...others, [place]: text };
  const rest = without(draft.cells, passage.id);
  return {
    ...draft,
    cells: Object.keys(cells).length > 0 ? { ...rest, [passage.id]: cells } : rest,
  };
}

export function withRemoved(draft: Draft, passage: Passage, isRemoved: boolean): Draft {
  const others = draft.removed.filter((id) => id !== passage.id);
  return { ...draft, removed: isRemoved ? [...others, passage.id] : others };
}

export function withAdded(draft: Draft, page: number, after: string | null, text = ''): Draft {
  const key = Math.max(0, ...draft.added.map((one) => one.key)) + 1;
  return { ...draft, added: [...draft.added, { key, page, after, text }] };
}

/** Puts an earlier correction into the draft, at the place that the engine found for it. */
export function withEarlier(draft: Draft, earlier: Schemas['EarlierCorrection']): Draft {
  const { kind, page, passage_id: id, after, cells } = earlier;
  if (kind === 'added') return withAdded(draft, page, id, after ?? '');
  if (!id) return draft;
  if (kind === 'removed') {
    return { ...draft, removed: [...draft.removed.filter((one) => one !== id), id] };
  }
  if (cells.length > 0) {
    const changed = Object.fromEntries(cells.map((c) => [`${c.row}-${c.column}`, c.text]));
    return { ...draft, cells: { ...draft.cells, [id]: { ...draft.cells[id], ...changed } } };
  }
  return { ...draft, texts: { ...draft.texts, [id]: after ?? '' } };
}

export function asCorrection(draft: Draft, textId: string): Schemas['CorrectText'] {
  const kept = (id: string) => !draft.removed.includes(id);
  return {
    text_id: textId,
    texts: Object.entries(draft.texts)
      .filter(([id]) => kept(id))
      .map(([passage_id, text]) => ({ passage_id, text })),
    tables: Object.entries(draft.cells)
      .filter(([id]) => kept(id))
      .map(([passage_id, cells]) => ({
        passage_id,
        cells: Object.entries(cells).map(([place, text]) => {
          const [row = 0, column = 0] = place.split('-').map(Number);
          return { row, column, text };
        }),
      })),
    removed: [...draft.removed],
    added: draft.added
      .filter(({ text }) => text.trim())
      .map(({ page, after, text }) => ({ page, after, text })),
  };
}
