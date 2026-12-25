/** The words and symbols for each state, in one place. */
import type { Schemas } from '@nexgile/api-client';
import {
  formatNumber,
  formatShare,
  type IconName,
  plural,
  StatusLabel,
  type Tone,
} from '@nexgile/ui';

type State = { tone: Tone; words: string; icon?: IconName };

export const DOCUMENT_STATES: Record<Schemas['DocumentState'], State> = {
  ready: { tone: 'good', words: 'Ready' },
  needs_review: { tone: 'warn', words: 'Waiting for review', icon: 'stateWaiting' },
  stored: { tone: 'info', words: 'Not read yet', icon: 'stateWaiting' },
  listed: { tone: 'quiet', words: 'Found, not stored yet' },
  skipped: { tone: 'warn', words: 'Skipped' },
  excluded: { tone: 'quiet', words: 'Left out', icon: 'stateOff' },
  held: { tone: 'warn', words: 'Held back', icon: 'statePaused' },
  deleted: { tone: 'quiet', words: 'Gone from the source', icon: 'stateOff' },
};

const SYNC_STATES: Record<string, State> = {
  queued: { tone: 'info', words: 'Waits for its turn', icon: 'stateWaiting' },
  running: { tone: 'info', words: 'Running', icon: 'stateRunning' },
  paused: { tone: 'warn', words: 'Paused', icon: 'statePaused' },
  finished: { tone: 'good', words: 'Finished' },
  failed: { tone: 'bad', words: 'Failed' },
  cancelled: { tone: 'quiet', words: 'Stopped', icon: 'stateOff' },
  waiting: { tone: 'warn', words: 'Waits for your answer', icon: 'stateWaiting' },
};

const ENTRY_KINDS: Record<string, State> = {
  added: { tone: 'good', words: 'Added', icon: 'add' },
  changed: { tone: 'info', words: 'New version', icon: 'edit' },
  moved: { tone: 'info', words: 'Moved', icon: 'arrowRight' },
  restored: { tone: 'good', words: 'Back again', icon: 'refresh' },
  deleted: { tone: 'quiet', words: 'Gone', icon: 'stateOff' },
  skipped: { tone: 'warn', words: 'Skipped' },
  held: { tone: 'warn', words: 'Held back', icon: 'statePaused' },
  access: { tone: 'info', words: 'Other people may see it', icon: 'edit' },
};

export const REPORT_KINDS = Object.entries(ENTRY_KINDS).map(([kind, { words }]) => ({
  kind,
  words,
}));

const TRIGGERS: Record<string, string> = {
  manual: 'Started by hand',
  schedule: 'On schedule',
  upload: 'Upload',
};

function Label({ state, code }: { state: State | undefined; code: string }) {
  if (!state) return <StatusLabel tone="quiet">{code}</StatusLabel>;
  return (
    <StatusLabel tone={state.tone} {...(state.icon ? { icon: state.icon } : {})}>
      {state.words}
    </StatusLabel>
  );
}

export function DocumentStateLabel({ state }: { state: Schemas['DocumentState'] }) {
  return <Label state={DOCUMENT_STATES[state]} code={state} />;
}

export function SyncStateLabel({ state }: { state: string }) {
  return <Label state={SYNC_STATES[state]} code={state} />;
}

export function EntryKindLabel({ kind }: { kind: string }) {
  return <Label state={ENTRY_KINDS[kind]} code={kind} />;
}

export function triggerWords(trigger: string): string {
  return TRIGGERS[trigger] ?? trigger;
}

export function countOf(sync: Schemas['SyncReport'], name: string): number {
  const value = sync.counts[name];
  return typeof value === 'number' ? value : 0;
}

/** One sentence for a sync: "1,000 files found: 980 added, 20 skipped." */
export function summary(sync: Schemas['SyncReport']): string {
  const found = countOf(sync, 'found');
  const parts = [
    ['added', 'added'],
    ['changed', 'changed'],
    ['moved', 'moved'],
    ['restored', 'back again'],
    ['deleted', 'gone'],
    ['held', 'held back'],
    ['skipped', 'skipped'],
    ['unchanged', 'unchanged'],
  ].flatMap(([name = '', words = '']) => {
    const count = countOf(sync, name);
    return count > 0 ? [`${formatNumber(count)} ${words}`] : [];
  });
  const start = `${plural(found, 'file', 'files')} found`;
  const access = countOf(sync, 'access');
  const narrowed = countOf(sync, 'narrowed');
  return [
    parts.length > 0 ? `${start}: ${parts.join(', ')}.` : `${start}.`,
    ...(access > 0
      ? [
          `Who may see it changed for ${formatNumber(access)}, for ${formatNumber(narrowed)} to fewer people.`,
        ]
      : []),
  ].join(' ');
}

export function mediaTypeWords(mediaType: string | null | undefined): string {
  if (!mediaType) return 'not known';
  return MEDIA_TYPES[mediaType] ?? mediaType;
}

const OFFICE = 'application/vnd.openxmlformats-officedocument';

export const MEDIA_TYPES: Record<string, string> = {
  'application/pdf': 'PDF',
  [`${OFFICE}.wordprocessingml.document`]: 'Word',
  [`${OFFICE}.spreadsheetml.sheet`]: 'Excel',
  [`${OFFICE}.presentationml.presentation`]: 'PowerPoint',
  'text/html': 'Web page',
  'text/plain': 'Text',
  'text/markdown': 'Markdown',
  'text/csv': 'Table (CSV)',
  'message/rfc822': 'Email',
  'image/png': 'Picture (PNG)',
  'image/jpeg': 'Picture (JPEG)',
  'image/tiff': 'Picture (TIFF)',
  'image/webp': 'Picture (WebP)',
};

const PASSAGE_KINDS: Record<Schemas['PassageKind'], string> = {
  title: 'Title',
  heading: 'Heading',
  paragraph: 'Paragraph',
  list_item: 'List item',
  table: 'Table',
  form_field: 'Form field',
  caption: 'Caption',
  code: 'Code',
  formula: 'Formula',
  footnote: 'Footnote',
  page_header: 'Header of the page',
  page_footer: 'Footer of the page',
  other: 'Text',
};

export function passageWords({
  kind,
  repeated,
}: Schemas['DocumentPage']['passages'][number]): string {
  const words = PASSAGE_KINDS[kind];
  return repeated ? `${words}, repeats on other pages and stays out of training pairs` : words;
}

/** Text that came from the file itself is certain, so nothing is said about it. */
export function confidenceWords(confidence: number | null | undefined): string | null {
  return confidence == null || confidence === 1 ? null : `confidence ${formatShare(confidence)}`;
}

export function methodWords({ method, confidence }: Schemas['DocumentPage']): string {
  const sure = confidence === null ? '' : `, with a confidence of ${formatShare(confidence)}`;
  switch (method) {
    case 'ocr':
      return `Read from the picture of the page with OCR${sure}.`;
    case 'mixed':
      return `Read from the text in the file and from its pictures with OCR${sure}.`;
    case 'text_layer':
      return 'Read from the text in the file.';
    default:
      return 'No text was read here.';
  }
}
