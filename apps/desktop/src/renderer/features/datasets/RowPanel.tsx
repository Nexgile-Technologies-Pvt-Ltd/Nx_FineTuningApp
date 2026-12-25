/** One row: its text, its state, and the trail to the passage, the document and the folder. */
import { type Schemas, unwrap } from '@nexgile/api-client';
import {
  Button,
  Card,
  CheckboxField,
  DiffView,
  ErrorState,
  Form,
  formatDateTime,
  KeyValueList,
  Load,
  Notice,
  StatusLabel,
  TextAreaField,
  TextField,
  useForm,
  useRequest,
} from '@nexgile/ui';
import { useState } from 'react';
import { Link } from 'react-router';
import { engine } from '../../app/engine';
import { type Message, type Row, type RowDetails, useAction } from './api';
import {
  BLIND,
  CheckLabel,
  DECISION,
  FLAG,
  LEFT_OUT,
  MISTAKE,
  messageText,
  PURPOSE,
  pagesOf,
  ReviewLabel,
  roleName,
  SIDE,
  wholeText,
} from './labels';
import { Looked } from './Looked';

type Passage = Schemas['DatasetPassage'];

const PASSAGE_STATE = {
  available: <StatusLabel tone="good">{FLAG.available}</StatusLabel>,
  changed: <StatusLabel tone="warn">{FLAG.changed}</StatusLabel>,
  excluded: <StatusLabel tone="warn">{FLAG.excluded}</StatusLabel>,
  deleted: <StatusLabel tone="warn">{FLAG.deleted}</StatusLabel>,
  missing: <StatusLabel tone="bad">{FLAG.missing}</StatusLabel>,
} satisfies Record<Passage['state'], unknown>;

export function Messages({ messages, which }: { messages: readonly Message[]; which?: string }) {
  return messages.map((message, index) => (
    // The order of the messages never changes, so the position names them.
    <div key={`${index}-${message.role}`}>
      <strong>{roleName(message.role, which)}</strong>
      <p dir="auto" className="ds-text">
        {messageText(message)}
      </p>
    </div>
  ));
}

/** Why one answer of a pair is better, and what is wrong with the other. */
function Why({ preference }: { preference: NonNullable<Row['preference']> }) {
  const { reason, mistake, harmful, rejected_teacher } = preference;
  return (
    <>
      <div>
        <strong>Why the better answer is better</strong>
        <p dir="auto" className="ds-text">
          {reason ?? 'Nobody has said why.'}
        </p>
      </div>
      {(mistake || rejected_teacher) && (
        <KeyValueList
          items={[
            ...(mistake ? [{ label: 'Mistake in the worse answer', value: MISTAKE[mistake] }] : []),
            ...(rejected_teacher
              ? [{ label: 'Worse answer written by', value: rejected_teacher }]
              : []),
          ]}
        />
      )}
      {harmful && (
        <div>
          <StatusLabel tone="warn">Harmful content in the worse answer</StatusLabel>
        </div>
      )}
    </>
  );
}

export function RowText({ row }: { row: Row }) {
  if (row.hidden) {
    return (
      <Notice tone="info" title={BLIND}>
        Its text is shown nowhere, so that nobody can train on it. Its test set can be changed on
        the screen for evaluation.
      </Notice>
    );
  }
  return (
    <div className="nx-stack">
      <Messages messages={row.messages} />
      <Messages messages={row.chosen} which="Better" />
      <Messages messages={row.rejected} which="Worse" />
      {row.preference && <Why preference={row.preference} />}
    </div>
  );
}

// What the check left out. A person can put it back for good.
const CHECKED_OUT: ReadonlySet<Row['left_out']> = new Set([
  'not_supported',
  'not_better',
  'answered',
]);

/** What the check found, and by whom it was found. */
function Support(props: {
  support: Schemas['DatasetSupport'];
  passages: readonly Passage[];
  row: Row;
}) {
  const { support, row } = props;
  const { looked } = support;
  const source = [...props.passages, ...(looked?.closest ?? [])].find(
    (passage) => passage.chunk_id === support.chunk_id,
  );
  const title =
    row.purpose === 'not_in_documents'
      ? 'Do the documents really not answer it?'
      : row.kind === 'preference'
        ? 'Is the better answer better?'
        : 'Does the passage support it?';
  return (
    <Card title={title}>
      <div className="nx-stack">
        <p dir="auto">{support.reason}</p>
        {support.sentence && (
          <figure className="ds-quote">
            <blockquote dir="auto">{support.sentence}</blockquote>
            {source && <figcaption>{source.document_name}</figcaption>}
          </figure>
        )}
        {support.own_work && (
          <Notice tone="warn" title="The judge checked its own work">
            {support.judge} also wrote this row.
          </Notice>
        )}
        <p>
          Checked {support.judge ? `by ${support.judge}` : 'with simple rules, without a judge'},{' '}
          {formatDateTime(support.checked_at)}.
          {!looked && ' This does not say that the passage is right.'}
        </p>
        {looked && <Looked looked={looked} />}
      </div>
    </Card>
  );
}

/** What a reviewer decided, and why. */
export function ReviewNote({ review }: { review: Schemas['DatasetReviewDetails'] }) {
  return (
    <Notice
      tone="info"
      title={`${DECISION[review.decision]} by ${review.decided_by}, ${formatDateTime(review.decided_at)}`}
    >
      <div className="nx-stack">
        {review.points.length > 0 && (
          <div>
            These points were not met:
            <ul className="ds-points">
              {review.points.map((point) => (
                <li key={point} dir="auto">
                  {point}
                </li>
              ))}
            </ul>
          </div>
        )}
        {review.comment && (
          <p dir="auto" className="ds-text">
            {review.comment}
          </p>
        )}
        <p>
          Version {review.rubric_version} of the rubric
          {review.old_rubric && ', which was changed after this decision'}.
        </p>
      </div>
    </Notice>
  );
}

/** The screen for documents. It opens the version that this row was made from, and marks the passage. */
function documentPath(passage: Passage): string {
  const query = new URLSearchParams({ version: passage.document_version });
  if (passage.page !== null) query.set('page', String(passage.page));
  if (passage.start !== null && passage.end !== null) {
    query.set('start', String(passage.start));
    query.set('end', String(passage.end));
  }
  return `/sources/documents/${encodeURIComponent(passage.document_id)}?${query}`;
}

function Trail({ details }: { details: RowDetails }) {
  return (
    <Card title="Where it comes from">
      <div className="nx-stack">
        <p>{details.written}.</p>
        {details.teacher && (
          <KeyValueList
            items={[
              { label: 'Model', value: details.teacher.model_id },
              {
                label: 'Terms',
                value:
                  [details.teacher.terms_name, details.teacher.terms_version]
                    .filter(Boolean)
                    .join(', ') || 'no data',
              },
              { label: 'Prompt version', value: details.teacher.prompt_version ?? 'no data' },
              ...(details.teacher.approver
                ? [{ label: 'Approved by', value: details.teacher.approver }]
                : []),
            ]}
          />
        )}
        {details.row.purpose === 'not_in_documents' && details.passages.length > 0 && (
          <p>The question was written for this passage, which does not answer it.</p>
        )}
        {details.passages.length === 0 ? (
          <p>This row names no document.</p>
        ) : (
          <ol className="ds-trail" aria-label="Passages">
            {details.passages.map((passage) => (
              <li key={passage.chunk_id}>
                {PASSAGE_STATE[passage.state]}
                <KeyValueList
                  items={[
                    { label: 'Folder', value: passage.folder },
                    {
                      label: 'Document',
                      value: `${passage.document_name}, version ${passage.document_version}`,
                    },
                    {
                      label: 'Passage',
                      value:
                        [passage.heading, pagesOf(passage)].filter(Boolean).join(', ') ||
                        passage.chunk_id,
                    },
                    {
                      label: 'Digest of the document',
                      value: <code className="ds-digest">{passage.document_digest}</code>,
                    },
                  ]}
                />
                {passage.note && <p>{passage.note}</p>}
                {(passage.state === 'available' || passage.state === 'changed') && (
                  <p>
                    <Link to={documentPath(passage)}>Open the document at this place</Link>
                  </p>
                )}
                {passage.chunk_text && (
                  <blockquote dir="auto" className="ds-text">
                    {passage.chunk_text}
                  </blockquote>
                )}
              </li>
            ))}
          </ol>
        )}
      </div>
    </Card>
  );
}

function EditRow(props: {
  versionId: string;
  row: Row;
  onSaved: (details: RowDetails) => void;
  onCancel: () => void;
}) {
  const { row, versionId } = props;
  const parts = [
    { name: 'messages', which: '', messages: row.messages },
    { name: 'chosen', which: 'Better', messages: row.chosen },
    { name: 'rejected', which: 'Worse', messages: row.rejected },
  ] as const;
  const initial: Record<string, string> = { category: row.category ?? '' };
  for (const part of parts) {
    for (const [index, message] of part.messages.entries()) {
      initial[`${part.name}-${index}`] = message.content ?? '';
    }
  }
  const pair = row.kind === 'preference';
  const [harmful, setHarmful] = useState(row.preference?.harmful ?? false);
  if (pair) initial.reason = row.preference?.reason ?? '';
  const form = useForm({
    initial,
    onSubmit: async (values) => {
      const edited = (name: string, messages: readonly Message[]) =>
        messages.map((message, index) => ({
          ...message,
          content:
            message.content === null && !values[`${name}-${index}`]
              ? null
              : (values[`${name}-${index}`] ?? ''),
        }));
      props.onSaved(
        await unwrap(
          engine.PATCH('/api/v1/datasets/versions/{version_id}/rows/{row_id}', {
            params: { path: { version_id: versionId, row_id: row.row_id } },
            body: {
              messages: edited('messages', row.messages),
              ...(pair && {
                chosen: edited('chosen', row.chosen),
                rejected: edited('rejected', row.rejected),
                harmful,
                ...(values.reason?.trim() && { reason: values.reason.trim() }),
              }),
              ...(values.category?.trim() && { category: values.category.trim() }),
            },
          }),
        ),
      );
    },
  });
  return (
    <Form form={form} submitLabel="Save row" onCancel={props.onCancel}>
      {parts.flatMap((part) =>
        part.messages.map((message, index) => (
          <TextAreaField
            key={`${part.name}-${index}`}
            label={roleName(message.role, part.which)}
            {...form.field(`${part.name}-${index}`)}
            value={form.values[`${part.name}-${index}`] ?? ''}
          />
        )),
      )}
      {pair && (
        <>
          <TextField
            label="Why is the better answer better?"
            maxLength={5000}
            {...form.field('reason')}
            value={form.values.reason ?? ''}
          />
          <CheckboxField
            label="The worse answer has harmful content"
            checked={harmful}
            onChange={setHarmful}
          />
        </>
      )}
      <TextField
        label="Category"
        optional
        maxLength={200}
        {...form.field('category')}
        value={form.values.category ?? ''}
      />
    </Form>
  );
}

export function RowPanel(props: {
  versionId: string;
  rowId: string;
  draft: boolean;
  /** Something in the row was changed. */
  onChanged: () => void;
}) {
  const { versionId, rowId, draft, onChanged } = props;
  const [editing, setEditing] = useState(false);
  const action = useAction();
  const details = useRequest(
    (signal) =>
      unwrap(
        engine.GET('/api/v1/datasets/versions/{version_id}/rows/{row_id}', {
          params: { path: { version_id: versionId, row_id: rowId } },
          signal,
        }),
      ),
    [versionId, rowId],
  );
  const reload = () => {
    if (details.status === 'ready') details.reload();
    onChanged();
  };
  const move = (where: 'leave-out' | 'put-back') =>
    action
      .run(() => {
        const request = { params: { path: { version_id: versionId } }, body: { row_ids: [rowId] } };
        return unwrap(
          where === 'leave-out'
            ? engine.POST('/api/v1/datasets/versions/{version_id}/rows/leave-out', request)
            : engine.POST('/api/v1/datasets/versions/{version_id}/rows/put-back', request),
        );
      })
      .then((done) => done && reload());

  return (
    <Load state={details} loadingLabel="Loading the row">
      {(data) => (
        <div className="nx-stack">
          {data.row.left_out && (
            <Notice tone="warn" title={LEFT_OUT[data.row.left_out].title}>
              It stays in the draft and does not go into the frozen version.
              {CHECKED_OUT.has(data.row.left_out) &&
                ' If you put it back, later checks leave it in.'}
              {data.row.left_out === 'for_testing' &&
                ' Each conversation is used once, so a freeze leaves this row out again unless you change its question.'}
            </Notice>
          )}
          {editing ? (
            <EditRow
              versionId={versionId}
              row={data.row}
              onCancel={() => setEditing(false)}
              onSaved={() => {
                setEditing(false);
                reload();
              }}
            />
          ) : (
            <>
              <RowText row={data.row} />
              {draft && (
                <div className="nx-row">
                  {!data.row.hidden && (
                    <Button icon="edit" onClick={() => setEditing(true)}>
                      Edit row
                    </Button>
                  )}
                  <Button
                    busy={action.busy}
                    onClick={() => void move(data.row.left_out ? 'put-back' : 'leave-out')}
                  >
                    {data.row.left_out ? 'Put back' : 'Leave out'}
                  </Button>
                </div>
              )}
              {action.problem && <ErrorState problem={action.problem} compact />}
            </>
          )}
          <div className="nx-row">
            <CheckLabel check={data.row.check} />
            <ReviewLabel review={data.row.review} />
            {data.row.synthetic && <StatusLabel tone="warn">Made up</StatusLabel>}
          </div>
          {data.review && <ReviewNote review={data.review} />}
          {data.support && (
            <Support support={data.support} passages={data.passages} row={data.row} />
          )}
          <KeyValueList
            items={[
              { label: 'Teaches the model to', value: PURPOSE[data.row.purpose] },
              { label: 'Side', value: SIDE[data.row.split] },
              { label: 'Category', value: data.row.category ?? 'none' },
              ...(data.row.written_at
                ? [{ label: 'Last changed', value: formatDateTime(data.row.written_at) }]
                : []),
            ]}
          />
          {data.original && !data.row.hidden && (
            <DiffView
              label="Last edit"
              before={wholeText(data.original)}
              after={wholeText(data.row)}
              beforeLabel="the original"
              afterLabel="this row"
            />
          )}
          <Trail details={data} />
        </div>
      )}
    </Load>
  );
}
