/** What the screens about access share: the words, and what a person enters (SRC-6). */
import type { Schemas } from '@nexgile/api-client';
import { formatNumber, plural } from '@nexgile/ui';

export type SourceSharing = Schemas['SourceSharing'];
export type Access = Schemas['DocumentAccessInfo'];
export type Gate = Schemas['Gate'];
export type Grant = Schemas['GrantInfo'];
export type Grantee = Schemas['GranteeInfo'];
export type NewSharing = Schemas['NewSharing'];
type Audience = Schemas['Audience'];
type Source = Schemas['SourceInfo'];

export const documentsWords = (count: number) => plural(count, 'document', 'documents');

export function narrowedAddress(projectId: string, sourceId?: string): string {
  const source = sourceId ? `&source=${sourceId}` : '';
  return `/sources/access?project=${encodeURIComponent(projectId)}${source}`;
}

export function sourceAddress({ id, project_id }: Pick<Source, 'id' | 'project_id'>): string {
  return `/sources/connections/${id}?project=${encodeURIComponent(project_id)}`;
}

/** The answers to “Who may see these documents?”, the narrowest one first. */
export const AUDIENCES: { value: Exclude<Audience, 'not_said'>; label: string; hint: string }[] = [
  {
    value: 'project',
    label: 'Only the people of this project',
    hint: 'Choose this when you are not sure. You can change it later.',
  },
  { value: 'chosen', label: 'Certain people and groups', hint: 'You name them below.' },
  {
    value: 'company',
    label: 'Everybody in the company',
    hint: 'For documents such as public price lists and the staff handbook.',
  },
];

/** What a person entered for a source, in words. */
export function audienceWords({ audience, people, groups }: NewSharing): string {
  if (audience === 'not_said') return 'Nobody has said it yet';
  if (audience !== 'chosen') {
    return AUDIENCES.find(({ value }) => value === audience)?.label ?? audience;
  }
  return [...(groups ?? []), ...(people ?? [])].join(', ');
}

const KINDS: Record<Schemas['GranteeKind'], string> = {
  person: 'Person',
  group: 'Group',
  company: '',
  anyone: '',
};

/** "Group, 12 members, deleted at the source" */
export function granteeWords({ kind, mail, name, member_count, is_gone }: Grantee): string {
  return [
    KINDS[kind],
    mail && mail !== name ? mail : '',
    member_count !== null ? plural(member_count, 'member', 'members') : '',
    is_gone ? 'deleted at the source' : '',
  ]
    .filter(Boolean)
    .join(', ');
}

/** Where somebody got the access. */
export function originWords({ origin, through }: Grant): string {
  switch (origin) {
    case 'above':
      return through ? `From “${through}”` : 'From a folder above it';
    case 'place':
      return through ? `From the whole of “${through}”` : 'From the whole site, drive or space';
    case 'link':
      return 'With a link, so only for those who have it';
    case 'by_hand':
      return 'Entered in this app';
    default:
      return 'Given for the document itself';
  }
}

/** "Claims handlers, Ana Novak and 3 more" */
export function gateWords({ grants, count }: Gate, shown = 3): string {
  if (count === 0) return 'Only the people of this project';
  const names = grants.slice(0, shown).map(({ grantee }) => grantee.name);
  const more = count - names.length;
  return more > 0 ? `${names.join(', ')} and ${formatNumber(more)} more` : names.join(', ');
}

// What a person enters

export interface AudienceValues {
  audience: string;
  people: string;
  groups: string;
}

export function audienceValues(now?: NewSharing): AudienceValues {
  const { audience = 'not_said', people = [], groups = [] } = now ?? {};
  return {
    audience: audience === 'not_said' ? '' : audience,
    people: people.join('\n'),
    groups: groups.join('\n'),
  };
}

const entries = (text: string, between: RegExp) =>
  text
    .split(between)
    .map((entry) => entry.trim())
    .filter(Boolean);

export function audienceProblems(values: AudienceValues) {
  const people = entries(values.people, /[\s,;]+/);
  const strange = people.find((entry) => !/^[^@\s]+@[^@\s]+$/.test(entry));
  const isChosen = values.audience === 'chosen';
  const isEmpty = people.length === 0 && entries(values.groups, /\n/).length === 0;
  return {
    audience: values.audience ? null : 'Choose one. The app keeps it for every document here.',
    people: isChosen && strange ? `“${strange}” is not an email address.` : null,
    groups: isChosen && isEmpty ? 'Name at least one group or one person.' : null,
  };
}

export function toSharing(values: AudienceValues): NewSharing {
  const isChosen = values.audience === 'chosen';
  return {
    audience: values.audience as Audience,
    people: isChosen ? entries(values.people, /[\s,;]+/) : [],
    groups: isChosen ? entries(values.groups, /\n/) : [],
  };
}
