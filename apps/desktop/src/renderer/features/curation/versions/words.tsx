import { type Schemas, unwrap } from '@nexgile/api-client';
import { formatDate, StatusLabel } from '@nexgile/ui';
import { engine } from '../../../app/engine';

export type Overview = Schemas['VersionsOverview'];
export type Family = Schemas['VersionFamily'];
export type Version = Schemas['DocumentVersion'];
export type Facts = Schemas['VersionFacts'];
export type Decision = Schemas['VersionDecision'];

/** What holds for a document today. Always in words. */
export function VersionStateLabel({ row }: { row: Version }) {
  switch (row.state) {
    case 'in_force':
      return <StatusLabel tone="good">Applies</StatusLabel>;
    case 'starts_later':
      return <StatusLabel tone="info">Starts later</StatusLabel>;
    case 'kept':
      return <StatusLabel tone="good">Stays, the owner decided</StatusLabel>;
    case 'replaced':
      return <StatusLabel tone="warn">Replaced, to confirm</StatusLabel>;
    case 'replaced_later':
      return <StatusLabel tone="warn">Will be replaced, to confirm</StatusLabel>;
    case 'ask':
      return <StatusLabel tone="warn">Needs an answer</StatusLabel>;
    case 'retired':
      return <StatusLabel tone="quiet">Retired</StatusLabel>;
    case 'retires_later':
      return <StatusLabel tone="info">{`Retires on ${formatDate(row.replaced_from)}`}</StatusLabel>;
  }
}

const quoted = (texts: readonly string[]) => texts.map((text) => `“${text}”`).join(', ');

/** Who says it: a person, or the words of the document. */
function source(by: 'document' | 'person' | null, quotes: readonly string[]): string {
  if (by === 'person') return 'a person said so';
  return quotes.length > 0 ? `read from ${quoted(quotes)}` : '';
}

function line(label: string, value: string, by: string) {
  return { label, value: by ? `${value} (${by})` : value };
}

/** The evidence, one line for each thing. What nobody says is named too. */
export function factLines(facts: Facts): { label: string; value: string }[] {
  return [
    line(
      'Applies from',
      facts.effective_from === null ? 'Not known' : formatDate(facts.effective_from),
      source(facts.date_said_by, facts.date_quotes),
    ),
    line(
      'Area',
      facts.areas.join(', ') || 'Not named',
      source(facts.areas_said_by, facts.area_quotes),
    ),
    line(
      'Version',
      facts.version ?? 'Not named',
      source(facts.version_said_by, facts.version_quote ? [facts.version_quote] : []),
    ),
  ];
}

/** Why the app thinks that another version takes its place. */
export function reasonText(row: Version): string {
  const name = `“${row.successor_name ?? 'Another version'}”`;
  const day = formatDate(row.replaced_from);
  switch (row.state) {
    case 'replaced':
      return `${name} applies since ${day}, comes later and covers the same area.`;
    case 'replaced_later':
      return `${name} will apply from ${day}, comes later and covers the same area. Until then, this one stays in use.`;
    case 'retired':
      return `${name} applies since ${day}. This one gives no passages for training.`;
    case 'retires_later':
      return `${name} applies from ${day}. Until then, this one stays in use.`;
    default:
      return '';
  }
}

export function loadOverview(projectId: string, signal: AbortSignal): Promise<Overview> {
  return unwrap(
    engine.GET('/api/v1/curation/versions', {
      params: { query: { project_id: projectId } },
      signal,
    }),
  );
}
