/** The words for a removal: a withdrawn document or a person leaves the data (MON-9). */
import type { Schemas } from '@nexgile/api-client';
import type { Tone } from '@nexgile/ui';

export type Removal = Schemas['Removal'];
export type RemovalSummary = Schemas['RemovalSummary'];
export type RemovalItem = Schemas['RemovalItem'];
export type RemovalLine = Schemas['RemovalLine'];
export type RemovalReport = Schemas['RemovalReport'];
export type LineChoice = Schemas['LineChoice'];
export type SpellingsToConfirm = Schemas['SpellingsToConfirm'];
type Kind = RemovalItem['item']['kind'];

export const STATE: Record<RemovalSummary['state'], { words: string; tone: Tone }> = {
  searching: { words: 'Searches', tone: 'info' },
  to_confirm: { words: 'Confirm the spellings', tone: 'warn' },
  to_decide: { words: 'Decide about the plan', tone: 'warn' },
  working: { words: 'Removes', tone: 'info' },
  accepted: { words: 'Risk accepted', tone: 'warn' },
  done: { words: 'Ended', tone: 'good' },
  cancelled: { words: 'Cancelled', tone: 'quiet' },
};

export const REMOVAL_KIND: Record<RemovalSummary['kind'], string> = {
  documents: 'Documents',
  person: 'A person',
};

export const TOUCHED: Record<Kind, string> = {
  document: 'Document',
  dataset: 'Dataset version',
  version: 'Model version',
  test_set: 'Test set',
  prompts: 'Prompts and answers',
  copy: 'Exported copy',
};

export const OUTCOME: Record<RemovalItem['outcome'], { words: string; tone: Tone }> = {
  open: { words: 'Affected', tone: 'warn' },
  deleted: { words: 'Deleted', tone: 'good' },
  changed: { words: 'Changed', tone: 'good' },
  kept: { words: 'Kept, risk accepted', tone: 'warn' },
  gone: { words: 'Was deleted before', tone: 'quiet' },
  left: { words: 'Not deleted completely', tone: 'bad' },
  noted: { words: 'Outside of the app', tone: 'quiet' },
};

export const SPELLING: Record<Schemas['SpellingKind'], string> = {
  same: 'As you wrote it',
  order: 'Family name first',
  similar: 'Written in another way',
  initial: 'Only the first letter of the first name',
  mail: 'E-mail address',
  alone: 'Only the family name',
};

export const CHOICE: Record<LineChoice, { label: string; hint: string }> = {
  replace: {
    label: 'A new version first',
    hint: 'The app trains a new version without this data. The old versions go when the new one is live.',
  },
  take_out: {
    label: 'Delete the versions now',
    hint: 'What answers users now stops, and nothing takes its place until you release a new version.',
  },
  keep: {
    label: 'Keep them and accept the risk',
    hint: 'Until a day that you choose. Then somebody has to decide again.',
  },
};

/** The order in the lists: what is affected comes before what was gone already. */
const KINDS = Object.keys(TOUCHED) as Kind[];
export const byKind = (a: RemovalItem, b: RemovalItem) =>
  KINDS.indexOf(a.item.kind) - KINDS.indexOf(b.item.kind) ||
  Number(a.item.is_gone) - Number(b.item.is_gone);

/** The end of a day on this computer, as the engine wants it. */
export function endOfDay(day: string): string {
  const end = new Date(`${day}T00:00:00`);
  end.setDate(end.getDate() + 1);
  return end.toISOString();
}

const YEAR = 366;

/** Null for a day on which a risk can end, or what to choose instead. */
export function wrongDay(day: string): string | null {
  if (!day) return 'Choose a day.';
  const end = new Date(endOfDay(day)).getTime();
  const last = Date.now() + YEAR * 24 * 3600 * 1000;
  if (end > Date.now() && end <= last) return null;
  return 'Choose a day from today on, within one year.';
}

const ONE_PAGE = 50;

/** Short lists show their whole text. A long one scrolls, with one line in each row. */
export const layoutFor = (rows: readonly unknown[]) => (rows.length > ONE_PAGE ? 'scroll' : 'fit');
