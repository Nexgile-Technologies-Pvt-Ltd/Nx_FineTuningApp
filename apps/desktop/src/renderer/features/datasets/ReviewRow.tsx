/** A row that a person decides about: its text, its passages, and the keys. */
import {
  Button,
  Card,
  CheckboxField,
  DiffView,
  ErrorState,
  Notice,
  type Problem,
  StatusLabel,
  TextAreaField,
  TextField,
  useUnsavedChanges,
} from '@nexgile/ui';
import {
  type KeyboardEvent,
  type ReactNode,
  useCallback,
  useEffect,
  useRef,
  useState,
} from 'react';
import type { Decision, Message, RowDetails } from './api';
import { CheckLabel, pagesOf, PURPOSE, roleName, wholeText } from './labels';
import { Looked } from './Looked';
import { RowText } from './RowPanel';

// A longer look counts as this long, because the person may have left the desk (proposed).
const LONGEST_LOOK = 600;

const PARTS = [
  { name: 'messages', which: '' },
  { name: 'chosen', which: 'Better' },
  { name: 'rejected', which: 'Worse' },
] as const;

export type Texts = Record<(typeof PARTS)[number]['name'], Message[]> & {
  /** For a pair: why its better answer is better. */
  reason: string | null;
};

const textsOf = (details: RowDetails): Texts => ({
  messages: details.row.messages,
  chosen: details.row.chosen,
  rejected: details.row.rejected,
  reason: details.row.preference?.reason ?? null,
});

/** The reason for an edit or a rejection, and the new text of an edit. */
function ReasonForm(props: {
  kind: 'edit' | 'reject';
  details: RowDetails;
  points: readonly string[];
  busy: boolean;
  onSave: (points: number[], comment: string, texts: Texts | null) => void;
  onCancel: () => void;
}) {
  const { kind, details, points, busy, onSave, onCancel } = props;
  const [texts, setTexts] = useState(() => textsOf(details));
  const [missed, setMissed] = useState<ReadonlySet<number>>(new Set());
  const [comment, setComment] = useState('');
  const [wrong, setWrong] = useState<string | null>(null);
  const form = useRef<HTMLFormElement>(null);
  const changed = JSON.stringify(texts) !== JSON.stringify(textsOf(details));
  useUnsavedChanges(changed || missed.size > 0 || comment !== '');
  // The answer is what is edited most, and it comes last.
  const goTo = useCallback((what: 'answer' | 'points') => {
    const fields = form.current?.querySelectorAll<HTMLElement>(
      what === 'answer' ? 'textarea' : 'input[type=checkbox]',
    );
    fields?.item(what === 'answer' ? fields.length - 1 : 0)?.focus();
  }, []);
  useEffect(() => goTo(kind === 'edit' ? 'answer' : 'points'), [goTo, kind]);

  const toggle = (point: number) =>
    setMissed((old) => {
      const next = new Set(old);
      if (!next.delete(point)) next.add(point);
      return next;
    });
  const save = () => {
    if (busy) return;
    if (kind === 'edit' && !changed) {
      setWrong('Change the text first, or cancel and accept the row as it is.');
      goTo('answer');
    } else if (missed.size === 0 && !comment.trim()) {
      setWrong('Choose a point that it did not meet, or write a sentence.');
      goTo('points');
    } else onSave([...missed], comment, kind === 'edit' ? texts : null);
  };
  const onKeyDown = (event: KeyboardEvent<HTMLFormElement>) => {
    const target = event.target as HTMLElement;
    const inBox = target instanceof HTMLInputElement && target.type === 'checkbox';
    if (event.key === 'Escape') {
      event.preventDefault();
      event.stopPropagation();
      onCancel();
    } else if (event.key === 'Enter' && (inBox || event.ctrlKey || event.metaKey)) {
      event.preventDefault();
      save();
    } else if (inBox && /^[1-9]$/.test(event.key) && Number(event.key) <= points.length) {
      event.preventDefault();
      toggle(Number(event.key));
    }
  };

  return (
    <form
      ref={form}
      className="nx-stack"
      aria-label={kind === 'edit' ? 'Edit the row' : 'Reject the row'}
      onKeyDown={onKeyDown}
      onSubmit={(event) => {
        event.preventDefault();
        save();
      }}
    >
      {kind === 'edit' &&
        PARTS.flatMap(({ name, which }) =>
          texts[name].map((message, index) => (
            <TextAreaField
              key={`${name}-${index}`}
              label={roleName(message.role, which)}
              value={message.content ?? ''}
              onChange={(content) =>
                setTexts((old) => ({
                  ...old,
                  [name]: old[name].map((it, at) =>
                    at === index ? { ...it, content: content || null } : it,
                  ),
                }))
              }
            />
          )),
        )}
      {kind === 'edit' && details.row.kind === 'preference' && (
        <TextField
          label="Why is the better answer better?"
          maxLength={5000}
          value={texts.reason ?? ''}
          onChange={(reason) => setTexts((old) => ({ ...old, reason: reason || null }))}
        />
      )}
      <fieldset className="nx-field nx-fieldset">
        <legend className="nx-label">
          {kind === 'edit'
            ? 'Which points did it not meet before?'
            : 'Which points does it not meet?'}
        </legend>
        <div className="nx-hint">Press the number to choose a point.</div>
        {points.map((point, index) => (
          <CheckboxField
            key={point}
            label={`${index + 1}. ${point}`}
            checked={missed.has(index + 1)}
            onChange={() => toggle(index + 1)}
          />
        ))}
      </fieldset>
      <TextField
        label="In your words"
        optional={missed.size > 0}
        maxLength={2000}
        value={comment}
        onChange={setComment}
      />
      {wrong && (
        <div role="alert">
          <Notice tone="bad">{wrong}</Notice>
        </div>
      )}
      <div className="nx-row">
        <Button type="submit" variant="primary" busy={busy}>
          {kind === 'edit' ? 'Save the edit' : 'Reject the row'}
        </Button>
        <Button onClick={onCancel}>Cancel</Button>
        <span className="nx-hint">
          <kbd>{kind === 'edit' ? 'Ctrl Enter' : 'Enter'}</kbd> saves, <kbd>Esc</kbd> cancels.
        </span>
      </div>
    </form>
  );
}

function Passages({ details }: { details: RowDetails }) {
  if (details.passages.length === 0) return <p>This row names no passage. {details.written}.</p>;
  return (
    <div className="nx-stack">
      {details.passages.map((passage) => (
        <figure key={passage.chunk_id} className="ds-quote">
          <blockquote dir="auto" className="ds-text">
            {passage.chunk_text ?? 'The text of this passage is gone.'}
          </blockquote>
          <figcaption>
            {[passage.document_name, passage.heading, pagesOf(passage)].filter(Boolean).join(', ')}
          </figcaption>
        </figure>
      ))}
    </div>
  );
}

/** What waits for a decision, and the keys that make it. It starts when the row is there. */
export function ReviewRow(props: {
  label: string;
  details: RowDetails;
  /** The points of the rubric. */
  points: readonly string[];
  busy: boolean;
  problem: Problem | null;
  /** An expert who judges a row together with others does not change its text. */
  canEdit?: boolean;
  onDecide: (
    decision: Decision,
    said: { points: number[]; comment: string; seconds: number },
    texts: Texts | null,
  ) => void;
  onSkip?: () => void;
  onMove: (by: -1 | 1) => void;
  /** Stands above the row. */
  children?: ReactNode;
}) {
  const { label, details: data, points, busy, problem, canEdit = true, onSkip, onMove } = props;
  const [asking, setAsking] = useState<'edit' | 'reject' | null>(null);
  const region = useRef<HTMLElement>(null);
  const since = useRef(0);
  useEffect(() => {
    since.current = performance.now();
    // So that the keys work at once, and a screen reader starts at the row.
    region.current?.focus();
  }, []);

  const decide = (decision: Decision, missed: number[], comment: string, texts: Texts | null) => {
    const seconds = Math.min((performance.now() - since.current) / 1000, LONGEST_LOOK);
    props.onDecide(decision, { points: missed, comment, seconds }, texts);
  };
  const close = () => {
    setAsking(null);
    region.current?.focus();
  };
  const keys: Partial<Record<string, () => void>> = {
    a: () => decide('accept', [], '', null),
    r: () => setAsking('reject'),
    ArrowLeft: () => onMove(-1),
    ArrowRight: () => onMove(1),
  };
  if (canEdit) keys.e = () => setAsking('edit');
  if (onSkip) keys.s = onSkip;
  const onKeyDown = (event: KeyboardEvent<HTMLElement>) => {
    const target = event.target as HTMLElement;
    if (asking || event.ctrlKey || event.metaKey || event.altKey || event.repeat) return;
    if (target.closest('input, textarea, select')) return;
    const press = keys[event.key.length === 1 ? event.key.toLowerCase() : event.key];
    if (!press) return;
    event.preventDefault();
    press();
  };

  return (
    <section
      ref={region}
      tabIndex={-1}
      className="nx-stack ds-review"
      aria-label={label}
      onKeyDown={onKeyDown}
    >
      {props.children}
      <div className="ds-side-by-side">
        <Card
          title={data.row.kind === 'preference' ? 'Better and worse answer' : 'Question and answer'}
        >
          <div className="nx-stack">
            <RowText row={data.row} />
            <div className="nx-row">
              <CheckLabel check={data.row.check} />
              {data.row.synthetic && <StatusLabel tone="warn">Made up</StatusLabel>}
              {data.row.category && <span>Category: {data.row.category}</span>}
              {data.row.purpose !== 'answer' && (
                <span>Teaches the model to {PURPOSE[data.row.purpose]}</span>
              )}
            </div>
            {data.support && <p dir="auto">{data.support.reason}</p>}
          </div>
        </Card>
        {data.support?.looked ? (
          <Card title="No document should answer this">
            <Looked looked={data.support.looked} />
          </Card>
        ) : (
          <Card title="Passage">
            <Passages details={data} />
          </Card>
        )}
      </div>
      {data.review?.decision === 'edit' && data.original && (
        <DiffView
          label="The edit"
          before={wholeText(data.original)}
          after={wholeText(data.row)}
          beforeLabel="the original"
          afterLabel="the new text"
        />
      )}
      {problem && <ErrorState problem={problem} compact />}
      {asking ? (
        <Card title={asking === 'edit' ? 'Edit' : 'Reject'}>
          <ReasonForm
            key={asking}
            kind={asking}
            details={data}
            points={points}
            busy={busy}
            onCancel={close}
            onSave={(missed, comment, texts) => decide(asking, missed, comment, texts)}
          />
        </Card>
      ) : (
        <div className="nx-row">
          <Button variant="primary" busy={busy} aria-keyshortcuts="A" onClick={keys.a}>
            Accept <kbd>A</kbd>
          </Button>
          {canEdit && (
            <Button aria-keyshortcuts="E" onClick={keys.e}>
              Edit <kbd>E</kbd>
            </Button>
          )}
          <Button aria-keyshortcuts="R" onClick={keys.r}>
            Reject <kbd>R</kbd>
          </Button>
          {onSkip && (
            <Button aria-keyshortcuts="S" busy={busy} onClick={onSkip}>
              Skip <kbd>S</kbd>
            </Button>
          )}
          <Button aria-keyshortcuts="ArrowLeft" onClick={keys.ArrowLeft}>
            Back <kbd>←</kbd>
          </Button>
          <Button aria-keyshortcuts="ArrowRight" onClick={keys.ArrowRight}>
            Forward <kbd>→</kbd>
          </Button>
        </div>
      )}
    </section>
  );
}
