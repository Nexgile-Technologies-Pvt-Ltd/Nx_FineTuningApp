/** The words that the screens of traces share. */
import type { Schemas } from '@nexgile/api-client';
import { formatNumber, KeyValueList, plural, StatusLabel } from '@nexgile/ui';
import type { Assigned, LeftOut, Message, Origin, Side, State } from './requests';

/** The day in the time zone of this computer, such as "Dec 25, 2026". */
export function formatDay(iso: string): string {
  return new Intl.DateTimeFormat(undefined, { dateStyle: 'medium' }).format(new Date(iso));
}

/** Models answer in seconds, so one digit after the point helps to compare them. */
export function formatSeconds(ms: number): string {
  return `${formatNumber(ms / 1000, { maximumFractionDigits: ms < 1000 ? 2 : 1 })} s`;
}

export const STATES: Record<State, string> = {
  complete: 'Complete',
  cut_off: 'Cut off',
  failed: 'No answer',
};

export function StateLabel({ state }: { state: State }) {
  const tone = state === 'complete' ? 'good' : 'warn';
  return <StatusLabel tone={tone}>{STATES[state]}</StatusLabel>;
}

export const ORIGINS: Record<Origin, string> = {
  gateway: 'Gateway',
  langfuse: 'Langfuse',
  braintrust: 'Braintrust',
  opentelemetry: 'OpenTelemetry',
};

/** What a conversation may be used for. */
export const SIDES: Record<Side, string> = {
  free: 'Free',
  training: 'For training',
  testing: 'For testing',
  kept_out: 'Kept out',
};

export function SideLabel({ side }: { side: Side }) {
  const tone = side === 'kept_out' ? 'warn' : side === 'free' ? 'quiet' : 'info';
  return <StatusLabel tone={tone}>{SIDES[side]}</StatusLabel>;
}

const conversations = (count: number) => plural(count, 'conversation', 'conversations');

/** What happened after somebody chose cases for training or for testing. */
export function assignedInWords(done: Assigned, side: 'training' | 'testing'): string {
  const other = side === 'training' ? 'testing' : 'training';
  const said = [];
  if (done.assigned > 0) {
    const copies =
      done.copies > 0 ? `, and ${plural(done.copies, 'near copy', 'near copies')}` : '';
    said.push(`${conversations(done.assigned)}${copies}: now for ${side}.`);
  }
  if (done.already > 0) said.push(`${conversations(done.already)}: for ${side} before.`);
  if (done.taken > 0) {
    said.push(
      `${conversations(done.taken)}: left as they are, because they are for ${other} or kept out.`,
    );
  }
  return said.join(' ') || 'Nothing was changed.';
}

export const CONSENT: Record<Schemas['ConsentBasis'], string> = {
  request: 'The request itself said yes',
  agent: 'Everybody who uses this agent agreed',
  file: 'Everybody in the imported file agreed',
};

export const LEFT_OUT: Record<LeftOut, string> = {
  no_consent: 'No consent',
  cleaning_failed: 'Personal data could not be removed',
  held_back: 'Has data that your privacy rules hold back',
  language_not_checked: 'In a language that the app cannot check for personal data',
  too_large: 'Too large',
  no_room: 'Too many came at once',
  not_readable: 'Not readable',
  time_is_over: 'Older than the time that traces are kept',
};

export function LeftOutList({ counts }: { counts: Partial<Record<LeftOut, number>> }) {
  const items = (Object.keys(LEFT_OUT) as LeftOut[])
    .filter((reason) => counts[reason])
    .map((reason) => ({ label: LEFT_OUT[reason], value: formatNumber(counts[reason]) }));
  return items.length > 0 ? <KeyValueList items={items} /> : null;
}

const ROLES: Record<string, string> = {
  system: 'Instructions',
  user: 'User',
  assistant: 'Model',
  tool: 'Result of a tool',
};

const NOT_KEPT = {
  image: 'An image was here. The app keeps no images.',
  audio: 'A sound was here. The app keeps no sounds.',
  file: 'A file was here. The app keeps no files.',
  other: 'Something was here that the app cannot keep.',
} as const;

/** What people and models wrote. It is shown as plain text, whatever is in it. */
export function Said({ message }: { message: Message }) {
  return (
    <li className="traces-message">
      <h3>{ROLES[message.role] ?? message.role}</h3>
      {message.parts.length === 0 && <p className="nx-hint">Empty</p>}
      {message.parts.map((part, index) => {
        const key = `${index}-${part.kind}`;
        if (part.kind === 'text') {
          return (
            <p key={key} className="traces-text" dir="auto">
              {part.text}
            </p>
          );
        }
        if (part.kind === 'tool_call' || part.kind === 'tool_result') {
          return (
            <div key={key}>
              <p className="nx-hint">
                {part.kind === 'tool_call' ? 'Calls the tool ' : 'Result '}
                <code>{part.name || part.call_id}</code>
              </p>
              <pre className="traces-data">{part.text}</pre>
            </div>
          );
        }
        return (
          <p key={key} className="nx-hint">
            {NOT_KEPT[part.kind]}
          </p>
        );
      })}
    </li>
  );
}
