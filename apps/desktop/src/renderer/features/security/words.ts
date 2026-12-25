/** The words for what the engine calls by a code. */
import type { Schemas } from '@nexgile/api-client';
import type { Tone } from '@nexgile/ui';

export type Entry = Schemas['ActivityEntry'];
export type Category = Entry['category'];
export type Result = Entry['result'];
export type Connection = Schemas['ConnectionView'];
export type Destination = Schemas['DestinationView'];
export type Address = Schemas['AllowedAddress'];
export type Purpose = Address['purpose'];
export type SecretItem = Schemas['SecretView'];

export const CATEGORIES: Record<Category, string> = {
  data_read: 'Data read',
  generation: 'Model call',
  job: 'Job',
  test: 'Test',
  approval: 'Approval',
  deployment: 'Deployment',
  policy_change: 'Rule changed',
  change: 'Other change',
  security: 'Secrets and encryption',
  system: 'By the app itself',
};

export const RESULTS: Record<Result, { tone: Tone; words: string }> = {
  started: { tone: 'info', words: 'Started' },
  succeeded: { tone: 'good', words: 'Done' },
  failed: { tone: 'bad', words: 'Failed' },
  refused: { tone: 'warn', words: 'Refused' },
  cancelled: { tone: 'quiet', words: 'Cancelled' },
};

export const PURPOSES: Record<Purpose, string> = {
  source_sync: 'Read documents from a source',
  model_call: 'Send prompts to a model',
  model_download: 'Download models',
  training_server: 'Send data to a training server',
  pack_download: 'Download add-on packs',
  app_update: 'Update the app',
  list_update: 'Update price and licence lists',
  notification: 'Send notifications',
  export: 'Send results to another system',
  identity_provider: 'Sign people in',
  team_server: 'Work on a team server',
  tickets: 'Ask for approvals in a ticket tool',
  vault: 'Read secrets from your vault',
  document_reading: 'Send documents to your own reader',
  local_process: 'Talk to a part of this app',
  not_declared: 'No purpose given',
};

/** The engine has it already. It moves up when its description names it (#3). */
const MORE_PURPOSES: Record<string, string> = {
  key_service: 'Ask your key service for the key of the server',
};

export const purposeWords = (purpose: string) =>
  PURPOSES[purpose as Purpose] ?? MORE_PURPOSES[purpose] ?? purpose;

/** The page for each of these allows its address by itself. */
const NOT_BY_HAND: readonly Purpose[] = [
  'local_process',
  'not_declared',
  'identity_provider',
  'team_server',
  'tickets',
  'vault',
  'document_reading',
];

/** Those that a person can allow an address for. */
export const CHOICES = (Object.keys(PURPOSES) as Purpose[]).filter(
  (purpose) => !NOT_BY_HAND.includes(purpose),
);

export const REFUSALS: Record<NonNullable<Connection['refusal']>, string> = {
  not_allowed: 'Nobody allowed this address',
  internal_address: 'It leads into your network',
  not_encrypted: 'Not encrypted',
  bad_address: 'Not a usable address',
  name_not_found: 'Name not found',
  blocked_by_policy: 'Blocked by your company',
  outside_region: 'Outside the region of your data',
  offline_mode: 'The app works offline',
  check_failed: 'The check could not run',
};

export const CONNECTION_STATES: Record<Connection['state'], { tone: Tone; words: string }> = {
  open: { tone: 'info', words: 'Open' },
  done: { tone: 'good', words: 'Done' },
  failed: { tone: 'bad', words: 'Failed' },
  refused: { tone: 'warn', words: 'Refused' },
};

export const SECRET_STATES: Record<SecretItem['state'], { tone: Tone; words: string }> = {
  saved: { tone: 'good', words: 'Saved' },
  session_only: { tone: 'info', words: 'Until the app closes' },
  needs_entry: { tone: 'warn', words: 'Enter it again' },
  in_vault: { tone: 'good', words: 'In your vault' },
};

/** "datasets.version_frozen" becomes "Version frozen". */
export function actionWords(action: string): string {
  const words = action.slice(action.indexOf('.') + 1).replaceAll('_', ' ');
  return words.charAt(0).toUpperCase() + words.slice(1);
}

/** "row_count" becomes "Row count". */
export function detailWords(key: string): string {
  return actionWords(`.${key}`);
}

export function addressWords(item: { host: string; port: number }): string {
  if (!item.host) return 'Not readable';
  return item.port === 443 || item.port === 0 ? item.host : `${item.host}:${item.port}`;
}

/** The table with all rights is in docs/roles.md. */
export const ROLES: Record<Schemas['Role'], { title: string; explains: string }> = {
  admin: {
    title: 'Admin',
    explains:
      'Manages settings, budgets, prices and allowed models. Does not read documents or training data.',
  },
  builder: {
    title: 'Builder',
    explains: 'Connects sources, prepares data, trains and compares. Approves nothing.',
  },
  approver: {
    title: 'Approver',
    explains:
      'Writes the rules for a release, opens the blind test set, and approves datasets, models and routing. Nobody approves their own work.',
  },
  viewer: {
    title: 'Viewer',
    explains: 'Sees dashboards, lists, logs and evidence packs, and reviews answers.',
  },
};

/** The kinds of data that can have a time limit. */
export const DATA_KINDS: Record<Schemas['DataKind'], string> = {
  document: 'Documents',
  dataset: 'Dataset versions',
  checkpoint: 'Checkpoints',
  weights: 'Model versions',
  log: 'Logs',
  trace: 'Traces',
};

/** The day of a moment, where the user is. */
export function dayOf(moment: string): string {
  return new Intl.DateTimeFormat(undefined, { dateStyle: 'medium' }).format(new Date(moment));
}

/** The engine wants a reason of three letters or more for everything about deletion. */
export function whyProblem(why: string): string | null {
  return why.trim().length >= 3 ? null : 'Say why, in 3 letters or more.';
}

/** A day in the clock of this computer, as a date field has it. */
export function dayIn(days: number, now = new Date()): string {
  const day = new Date(now.getFullYear(), now.getMonth(), now.getDate() + days);
  const two = (part: number) => String(part).padStart(2, '0');
  return `${day.getFullYear()}-${two(day.getMonth() + 1)}-${two(day.getDate())}`;
}

/** The last second of a day from a date field. */
export function endOfDay(day: string): string {
  return new Date(`${day}T23:59:59`).toISOString();
}
