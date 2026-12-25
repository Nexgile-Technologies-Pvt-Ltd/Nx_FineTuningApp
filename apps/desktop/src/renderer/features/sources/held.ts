/** What the screens for unusual changes share: the addresses and the words. */
import type { Schemas } from '@nexgile/api-client';
import { formatNumber, plural } from '@nexgile/ui';

export type Batch = Schemas['HeldBatch'];
export type Held = Schemas['HeldInfo'];
export type Holding = Schemas['HoldingInfo'];
type Activity = Schemas['SyncActivity'];

export function heldAddress(projectId: string): string {
  return `/sources/held?project=${encodeURIComponent(projectId)}`;
}

const documents = (count: number) => plural(count, 'document', 'documents');

/** What a sync brought, beside a normal day. One line for each number. */
export function comparison(activity: Activity): { label: string; value: string }[] {
  const { brought, held, usual, busiest, days, limit, last_day } = activity;
  const isKnown = days > 0;
  return [
    {
      label: 'This sync',
      value: `${formatNumber(brought)} new or changed, ${formatNumber(held)} held back`,
    },
    ...(last_day > 0
      ? [{ label: 'In the 24 hours before', value: `${documents(last_day)} let in` }]
      : []),
    {
      label: 'A usual day with changes',
      value: isKnown ? documents(Math.round(usual)) : 'Not known yet',
    },
    ...(isKnown
      ? [
          {
            label: 'The busiest day in 90 days',
            value: `${documents(busiest)}. Something changed on ${plural(days, 'day', 'days')}`,
          },
        ]
      : []),
    {
      label: 'Limit for 24 hours',
      value: activity.checks_volume ? documents(limit) : 'Not checked',
    },
    { label: 'Documents before this sync', value: formatNumber(activity.documents) },
  ];
}

/** "Sam Doe (250, not approved), Ana Novak (3)" */
export function peopleWords({ people, people_count }: Pick<Batch, 'people' | 'people_count'>) {
  if (people.every(({ name }) => name === null)) return 'The source does not say';
  const words = people.map(({ name, count, is_approved }) => {
    const who = name ?? 'not known';
    return `${who} (${formatNumber(count)}${name && !is_approved ? ', not approved' : ''})`;
  });
  const more = people_count - people.length;
  return [...words, ...(more > 0 ? [`${formatNumber(more)} more`] : [])].join(', ');
}

/** "PDF (200, new here), Word (50)" */
export function typesWords(types: Batch['types']): string {
  return types
    .map(
      ({ label, count, is_known }) =>
        `${label} (${formatNumber(count)}${is_known ? '' : ', new here'})`,
    )
    .join(', ');
}

export const hasReason = (held: Held, ...codes: string[]) =>
  held.reasons.some(({ code }) => codes.includes(code));

/** The desktop app shows the address first and asks. In a browser, a new tab opens. */
export function openInBrowser(address: string) {
  const app = window.nx?.app;
  if (app) void app.openLink(address);
  else window.open(address, '_blank', 'noopener');
}
