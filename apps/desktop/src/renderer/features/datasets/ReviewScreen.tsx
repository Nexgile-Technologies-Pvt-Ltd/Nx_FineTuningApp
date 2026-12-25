/** Review one row after the other. Every step has a key, so that nobody needs the mouse. */
import { unwrap } from '@nexgile/api-client';
import {
  announce,
  Button,
  Card,
  CheckboxField,
  DiffView,
  EmptyState,
  ErrorState,
  formatNumber,
  Load,
  Notice,
  PageHeader,
  plural,
  StatusLabel,
  TextAreaField,
  TextField,
  useRequest,
  useUnsavedChanges,
} from '@nexgile/ui';
import { type KeyboardEvent, useCallback, useEffect, useRef, useState } from 'react';
import { Link } from 'react-router';
import { engine } from '../../app/engine';
import type { ScreenProps } from '../../app/feature';
import {
  type Decision,
  type Message,
  type Review,
  type ReviewHint,
  type ReviewItem,
  type RowDetails,
  useAction,
} from './api';
import './datasets.css';
import { CheckLabel, pagesOf, PURPOSE, ReviewLabel, roleName, wholeText } from './labels';
import { Looked } from './Looked';
import { ReviewNote, RowText } from './RowPanel';

const DECIDED: Record<Decision, ReviewItem['state']> = {
  accept: 'accepted',
  edit: 'edited',
  reject: 'rejected',
};
// A longer look counts as this long, because the person may have left the desk (proposed).
const LONGEST_LOOK = 600;

/** The row to go to: the next open one, then one before, then the skipped ones. */
export function nextPlace(items: readonly ReviewItem[], after: number): number | null {
  const wanted = (state: ReviewItem['state'], from: number) =>
    items.findIndex((item, index) => index > from && item.state === state);
  for (const found of [
    wanted('open', after),
    wanted('open', -1),
    wanted('skipped', after),
    wanted('skipped', -1),
  ]) {
    if (found >= 0) return found;
  }
  return null;
}

const PARTS = [
  { name: 'messages', which: '' },
  { name: 'chosen', which: 'Better' },
  { name: 'rejected', which: 'Worse' },
] as const;

type Texts = Record<(typeof PARTS)[number]['name'], Message[]> & {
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

function RowToReview(props: {
  versionId: string;
  sampleId: string;
  item: ReviewItem;
  points: readonly string[];
  onDecided: (decision: Decision, hint: ReviewHint | null) => void;
  onSkipped: () => void;
  onMove: (by: -1 | 1) => void;
}) {
  const { versionId, sampleId, item, points, onDecided, onSkipped, onMove } = props;
  const [asking, setAsking] = useState<'edit' | 'reject' | null>(null);
  const action = useAction();
  const region = useRef<HTMLElement>(null);
  const since = useRef(0);
  const path = { version_id: versionId, row_id: item.row_id };
  const details = useRequest(
    (signal) =>
      unwrap(
        engine.GET('/api/v1/datasets/versions/{version_id}/rows/{row_id}', {
          params: { path },
          signal,
        }),
      ),
    [versionId, item.row_id],
  );
  const ready = details.status === 'ready';
  useEffect(() => {
    if (!ready) return;
    since.current = performance.now();
    // So that the keys work at once, and a screen reader starts at the row.
    region.current?.focus();
  }, [ready]);

  const decide = (decision: Decision, missed: number[], comment: string, texts: Texts | null) =>
    void action.run(async () => {
      const seconds = Math.min((performance.now() - since.current) / 1000, LONGEST_LOOK);
      const { hint } = await unwrap(
        engine.PUT('/api/v1/datasets/versions/{version_id}/review/rows/{row_id}', {
          params: { path },
          body: { decision, points: missed, comment, seconds, ...texts },
        }),
      );
      onDecided(decision, hint);
    });
  const skip = () =>
    void action.run(async () => {
      await unwrap(
        engine.PUT(
          '/api/v1/datasets/versions/{version_id}/review/samples/{sample_id}/skipped/{row_id}',
          { params: { path: { ...path, sample_id: sampleId } } },
        ),
      );
      onSkipped();
    });
  const close = () => {
    setAsking(null);
    region.current?.focus();
  };
  const keys = {
    a: () => decide('accept', [], '', null),
    e: () => setAsking('edit'),
    r: () => setAsking('reject'),
    s: skip,
    ArrowLeft: () => onMove(-1),
    ArrowRight: () => onMove(1),
  };
  const onKeyDown = (event: KeyboardEvent<HTMLElement>) => {
    const target = event.target as HTMLElement;
    if (asking || !ready || event.ctrlKey || event.metaKey || event.altKey || event.repeat) return;
    if (target.closest('input, textarea, select')) return;
    const key = event.key.length === 1 ? event.key.toLowerCase() : event.key;
    if (!(key in keys)) return;
    event.preventDefault();
    keys[key as keyof typeof keys]();
  };

  return (
    <section
      ref={region}
      tabIndex={-1}
      className="nx-stack ds-review"
      aria-label="Row to review"
      onKeyDown={onKeyDown}
    >
      <Load state={details} loadingLabel="Loading the row">
        {(data) => (
          <>
            {data.review && <ReviewNote review={data.review} />}
            <div className="ds-side-by-side">
              <Card
                title={
                  data.row.kind === 'preference' ? 'Better and worse answer' : 'Question and answer'
                }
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
            {action.problem && <ErrorState problem={action.problem} compact />}
            {asking ? (
              <Card title={asking === 'edit' ? 'Edit' : 'Reject'}>
                <ReasonForm
                  key={asking}
                  kind={asking}
                  details={data}
                  points={points}
                  busy={action.busy}
                  onCancel={close}
                  onSave={(missed, comment, texts) => decide(asking, missed, comment, texts)}
                />
              </Card>
            ) : (
              <div className="nx-row">
                <Button variant="primary" busy={action.busy} aria-keyshortcuts="A" onClick={keys.a}>
                  Accept <kbd>A</kbd>
                </Button>
                <Button aria-keyshortcuts="E" onClick={keys.e}>
                  Edit <kbd>E</kbd>
                </Button>
                <Button aria-keyshortcuts="R" onClick={keys.r}>
                  Reject <kbd>R</kbd>
                </Button>
                <Button aria-keyshortcuts="S" busy={action.busy} onClick={keys.s}>
                  Skip <kbd>S</kbd>
                </Button>
                <Button aria-keyshortcuts="ArrowLeft" onClick={keys.ArrowLeft}>
                  Back <kbd>←</kbd>
                </Button>
                <Button aria-keyshortcuts="ArrowRight" onClick={keys.ArrowRight}>
                  Forward <kbd>→</kbd>
                </Button>
              </div>
            )}
          </>
        )}
      </Load>
    </section>
  );
}

function Reviewing({ versionId, review }: { versionId: string; review: Review }) {
  const { sample } = review;
  const [items, setItems] = useState<readonly ReviewItem[]>(() =>
    (sample?.items ?? []).filter((item) => item.state !== 'gone'),
  );
  const [place, setPlace] = useState(() => nextPlace(items, -1));
  const [hint, setHint] = useState<ReviewHint | null>(review.hint);
  const decided = items.filter((item) => item.state !== 'open' && item.state !== 'skipped').length;
  const skipped = items.filter((item) => item.state === 'skipped').length;
  const item = place === null ? undefined : items[place];

  if (!sample) {
    return (
      <EmptyState title="No sample yet">
        <Link to={`/datasets/versions/${versionId}?part=review`}>Choose rows for a review</Link>
      </EmptyState>
    );
  }
  const set = (state: ReviewItem['state'], said: string) => {
    if (place === null) return;
    const next = items.map((it, index) =>
      index === place ? { ...it, state, old_rubric: false } : it,
    );
    setItems(next);
    setPlace(nextPlace(next, place));
    announce(said);
  };
  if (!item || place === null) {
    return (
      <EmptyState
        title={items.length === 0 ? 'No row of this sample is left' : 'Every row has a decision'}
        action={
          items.length > 0 && (
            <Button onClick={() => setPlace(items.length - 1)}>Look at them again</Button>
          )
        }
      >
        <Link to={`/datasets/versions/${versionId}?part=review`}>See what the review says</Link>
      </EmptyState>
    );
  }
  return (
    <>
      <div className="nx-row">
        <strong>
          Row {formatNumber(place + 1)} of {formatNumber(items.length)}
        </strong>
        <span>
          {plural(decided, 'decision', 'decisions')}
          {skipped > 0 && `, ${formatNumber(skipped)} skipped`}
        </span>
        {item.state === 'skipped' ? (
          <StatusLabel tone="quiet">Skipped before</StatusLabel>
        ) : (
          item.state !== 'open' && item.state !== 'gone' && <ReviewLabel review={item.state} />
        )}
        {item.old_rubric && <StatusLabel tone="warn">With an older rubric</StatusLabel>}
      </div>
      {hint && (
        <Notice tone="info">
          You accepted the last {formatNumber(hint.rows)} rows in about{' '}
          {plural(Math.max(1, Math.round(hint.seconds)), 'second', 'seconds')} each. A short look at
          the passage finds mistakes that the answer hides.
        </Notice>
      )}
      <RowToReview
        // A new row starts without the form and the clock of the one before.
        key={`${item.row_id} ${item.state}`}
        versionId={versionId}
        sampleId={sample.id}
        item={item}
        points={review.rubric.points}
        onDecided={(decision, next) => {
          setHint(next);
          set(DECIDED[decision], DECIDED[decision]);
        }}
        onSkipped={() => set('skipped', 'skipped')}
        onMove={(by) => setPlace(Math.min(items.length - 1, Math.max(0, place + by)))}
      />
    </>
  );
}

export function ReviewScreen({ params }: ScreenProps) {
  const id = params.id ?? '';
  const review = useRequest(
    (signal) =>
      unwrap(
        engine.GET('/api/v1/datasets/versions/{version_id}/review', {
          params: { path: { version_id: id } },
          signal,
        }),
      ),
    [id],
  );
  return (
    <div className="nx-stack">
      <PageHeader
        title="Review"
        trail={<Link to={`/datasets/versions/${id}?part=review`}>Dataset version</Link>}
      >
        Compare each answer with its passage and the rubric. You can stop at any time, and go on at
        the same place.
      </PageHeader>
      <Load state={review} loadingLabel="Loading the review">
        {(found) => (
          <>
            <Reviewing key={found.sample?.id} versionId={id} review={found} />
            <details>
              <summary>Rubric, version {found.rubric.version}</summary>
              <ol className="ds-points">
                {found.rubric.points.map((point) => (
                  <li key={point} dir="auto">
                    {point}
                  </li>
                ))}
              </ol>
            </details>
          </>
        )}
      </Load>
    </div>
  );
}
