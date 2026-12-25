import { type Schemas, unwrap } from '@nexgile/api-client';
import { formatNumber, formatShare, plural, StatusLabel } from '@nexgile/ui';
import { engine } from '../../../app/engine';

export type Entry = Schemas['ConceptEntry'];
export type Overview = Schemas['ConceptMapOverview'];
export type State = Schemas['EntryState'];
export type Kind = Schemas['EntryKind'];
export type LinkKind = Schemas['LinkKind'];
export type Filter = Schemas['ConceptFilter'];

export const STATES: Record<State, { label: string; tone: 'good' | 'info' | 'quiet' }> = {
  draft: { label: 'To review', tone: 'info' },
  confirmed: { label: 'Confirmed', tone: 'good' },
  rejected: { label: 'Rejected', tone: 'quiet' },
};
export const KINDS: Record<Kind, string> = { term: 'Term', synonym: 'Other name', link: 'Link' };
/** Read it between two terms: "dental claim is a kind of claim". */
export const LINKS: Record<LinkKind, string> = {
  is_a: 'is a kind of',
  part_of: 'is a part of',
  broader: 'belongs under',
  related: 'goes with',
};
export const LINK_OPTIONS = (Object.keys(LINKS) as LinkKind[]).map((value) => ({
  value,
  label: LINKS[value],
}));
const REASONS: Record<NonNullable<Entry['reason']>, string> = {
  passage_changed: 'A document changed, and does not say this any more.',
  file_changed: 'A newer file says something else.',
};

export function StateLabel({ state }: { state: State }) {
  return <StatusLabel tone={STATES[state].tone}>{STATES[state].label}</StatusLabel>;
}

/** The whole entry in one line. */
export function entryText(entry: Entry): string {
  if (entry.kind === 'link' && entry.link_kind) {
    return `${entry.term?.text ?? '?'} ${LINKS[entry.link_kind]} ${entry.target?.text ?? '?'}`;
  }
  if (entry.kind === 'synonym') return `${entry.text}, another name of ${entry.term?.text ?? '?'}`;
  return entry.text;
}

export function reasonText(entry: Entry): string | null {
  return entry.reason ? REASONS[entry.reason] : null;
}

/** How sure the app is, in as many words as the column has room for. */
export function sureText(entry: Entry): string {
  if (entry.confidence !== null) return formatShare(entry.confidence);
  return entry.origin === 'file' ? 'From a file' : 'By a person';
}

export function foundText({ chunks }: Entry): string {
  if (chunks === null) return 'Not looked yet';
  return chunks === 0 ? 'Not found' : plural(chunks, 'chunk', 'chunks');
}

/** Where it comes from, as a sentence. */
export function originText(entry: Entry): string {
  if (entry.origin === 'model') {
    return (
      `Drafted by ${entry.source_name}, which found it in ${formatNumber(entry.found)} of ` +
      `${plural(entry.asked, 'passage', 'passages')} where it could stand.`
    );
  }
  return entry.origin === 'file'
    ? `From the file “${entry.source_name}”.`
    : `Added by ${entry.source_name}.`;
}

export function decide(projectId: string, entries: readonly string[], state: State) {
  return unwrap(
    engine.POST('/api/v1/curation/map/decisions', {
      body: { project_id: projectId, entry_ids: [...entries], state },
    }),
  );
}

export function countOf(overview: Overview, kind: Kind, state: State): number {
  return overview.counts.find((row) => row.kind === kind && row.state === state)?.count ?? 0;
}

export function countIn(overview: Overview, state: State): number {
  return overview.counts
    .filter((row) => row.state === state)
    .reduce((sum, row) => sum + row.count, 0);
}
