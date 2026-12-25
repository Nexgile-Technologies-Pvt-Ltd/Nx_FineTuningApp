import type { Schemas } from '@nexgile/api-client';
import { StatusLabel, type Tone } from '@nexgile/ui';

export type CheckedDocument = Schemas['CheckedDocument'];
export type Action = Schemas['PrivacyAction'];

export const ACTIONS: Record<Action, { label: string; hint: string }> = {
  label: { label: 'Replace with a label', hint: '“Ms Example” becomes [PERSON].' },
  stand_in: {
    label: 'Replace with a steady stand-in',
    hint: 'The same person becomes the same [PERSON 7Q2MX4KD] in every document.',
  },
  hold: { label: 'Hold the document back', hint: 'It waits until a person has looked at it.' },
  keep: { label: 'Leave it in the text', hint: 'It can end up in the training data.' },
};

const STATUS: Record<CheckedDocument['status'], { tone: Tone; words: string }> = {
  // Never "clean" or "free of personal data": the rules can miss something.
  nothing_found: { tone: 'quiet', words: 'Nothing found' },
  redacted: { tone: 'good', words: 'Redacted' },
  held: { tone: 'warn', words: 'On hold' },
  released: { tone: 'info', words: 'Released by a person' },
};

export function DocumentStatus({ document }: { document: CheckedDocument }) {
  const { tone, words } = STATUS[document.status];
  return (
    <>
      <StatusLabel tone={tone}>
        {document.kept_out_by_a_person ? 'Kept out by a person' : words}
      </StatusLabel>
      {document.original_deleted && <span className="nx-hint"> Original deleted</span>}
    </>
  );
}

export const STATUS_OPTIONS = [
  { value: 'all', label: 'All documents' },
  { value: 'held', label: 'On hold' },
  { value: 'released', label: 'Released by a person' },
  { value: 'redacted', label: 'Redacted' },
  { value: 'nothing_found', label: 'Nothing found' },
] as const;

export type StatusFilter = (typeof STATUS_OPTIONS)[number]['value'];

export function listOf(words: readonly string[]): string {
  return new Intl.ListFormat(undefined, { type: 'conjunction' }).format(words);
}
