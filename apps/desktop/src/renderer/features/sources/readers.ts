/** What the screens about readers share: the calls and the words (SRC-11). */
import { type Schemas, unwrap } from '@nexgile/api-client';
import { engine } from '../../app/engine';

export type Reader = Schemas['ReaderInfo'];
export type Readers = Schemas['ReadersInfo'];
export type ReaderKind = Schemas['ReaderKind'];
export type FileGroup = Schemas['FileGroup'];
export type Comparison = Schemas['ComparisonInfo'];

/** For the history, where the list of readers is not loaded. */
export const READER_WORDS: Record<ReaderKind, string> = {
  documents: 'Document reader',
  built_in: 'Built-in reader',
  server: 'Tika server of your company',
};

export function loadReaders(signal: AbortSignal): Promise<Readers> {
  return unwrap(engine.GET('/api/v1/sources/readers', { signal }));
}

/** Which reader each group of files of a source has. */
export function choiceOf(source: Schemas['SourceInfo'], known: Readers): Map<FileGroup, Reader> {
  const chosen = source.reading.readers ?? {};
  const found = new Map<FileGroup, Reader>();
  for (const { group } of known.groups) {
    const kind = chosen[group] ?? known.usual;
    const reader = known.readers.find((one) => one.kind === kind);
    if (reader) found.set(group, reader);
  }
  return found;
}

export const groupWords = (groups: readonly FileGroup[], known: Readers) =>
  known.groups
    .filter(({ group }) => groups.includes(group))
    .map(({ label }) => label)
    .join(', ');

export const readersAddress = (projectId: string) =>
  `/sources/readers?project=${encodeURIComponent(projectId)}`;

export const comparisonAddress = (projectId: string, comparisonId: string) =>
  `/sources/comparisons/${comparisonId}?project=${encodeURIComponent(projectId)}`;
