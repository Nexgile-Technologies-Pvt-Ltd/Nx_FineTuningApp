import { type Schemas, unwrap } from '@nexgile/api-client';
import { formatNumber, StatusLabel } from '@nexgile/ui';
import { engine } from '../../../app/engine';

export type Overview = Schemas['ChunkOverview'];
export type Settings = Schemas['ChunkSettingsModel'];
export type Sizes = Schemas['ChunkSizes'];
export type Chunk = Schemas['ChunkInfo'];
export type Preview = Schemas['ChunkPreview'];

export function settingsText(settings: Settings): string {
  const how = settings.method === 'headings' ? 'By heading' : 'By size';
  return `${how}, up to ${formatNumber(settings.size)} tokens, overlap ${formatNumber(settings.overlap)}`;
}

export function pagesText(chunk: Chunk): string {
  const { first_page: first, last_page: last } = chunk;
  if (first === null) return 'no pages';
  return last === null || last === first
    ? `page ${formatNumber(first)}`
    : `pages ${formatNumber(first)} to ${formatNumber(last)}`;
}

/** The headings above a passage. */
export function headingText(chunk: Chunk): string {
  return chunk.heading_path.join(' › ') || 'no heading';
}

/** Where a training pair is shown and changed. */
export function rowPath(pair: Schemas['ChunkPair']): string {
  return `/datasets/versions/${pair.dataset_version_id}?row=${pair.row_id}`;
}

const ONLY_TO_KNOW: ReadonlyArray<Schemas['ChunkFlag']> = ['no_headings', 'edited_by_hand'];

export function ChunkFlags({ chunk }: { chunk: Chunk }) {
  return chunk.flags.map((row) => (
    <StatusLabel key={row.flag} tone={ONLY_TO_KNOW.includes(row.flag) ? 'info' : 'warn'}>
      {row.title}
    </StatusLabel>
  ));
}

/** The text of a chunk. What it repeats from before is marked and named. */
export function ChunkText({ chunk }: { chunk: Chunk }) {
  const repeated = chunk.text.slice(0, chunk.repeated_chars);
  return (
    <>
      {repeated !== '' && (
        <span className="cur-repeated">
          <span className="cur-type">Repeated: </span>
          {repeated}
        </span>
      )}
      {chunk.text.slice(chunk.repeated_chars)}
    </>
  );
}

export function loadOverview(projectId: string, signal: AbortSignal): Promise<Overview> {
  return unwrap(
    engine.GET('/api/v1/curation/chunks', {
      params: { query: { project_id: projectId } },
      signal,
    }),
  );
}
