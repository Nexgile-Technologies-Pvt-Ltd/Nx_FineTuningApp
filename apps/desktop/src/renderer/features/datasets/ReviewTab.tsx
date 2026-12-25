/** Review a sample: choose the rows, write the rubric, and read what the decisions say. */
import { unwrap } from '@nexgile/api-client';
import {
  announce,
  Button,
  Card,
  ErrorState,
  Form,
  formatDuration,
  formatNumber,
  formatShare,
  KeyValueList,
  Load,
  Notice,
  NumberField,
  parseNumber,
  plural,
  Progress,
  RadioField,
  TextAreaField,
  useForm,
  useRequest,
} from '@nexgile/ui';
import { useState } from 'react';
import { useNavigate } from 'react-router';
import { engine } from '../../app/engine';
import {
  type Review,
  type ReviewMethod,
  type Share,
  useAction,
  type Version,
  type VersionDetails,
} from './api';
import { SharedReview } from './SharedReview';

const METHODS: ReadonlyArray<{ value: ReviewMethod; label: string; hint: string }> = [
  {
    value: 'random',
    label: 'Random',
    hint: 'Every row has the same chance. This sample speaks for the whole set.',
  },
  {
    value: 'balanced',
    label: 'Balanced',
    hint: 'As many rows from each category, so that small categories say something too.',
  },
  {
    value: 'doubtful',
    label: 'Most doubtful first',
    hint: 'Starts with the rows that the check rejected, doubted or left open. It finds mistakes, and says nothing about the whole set.',
  },
];

const isOpen = (state: string) => state === 'open' || state === 'skipped';

function NewSample({ version, onCancel }: { version: Version; onCancel?: () => void }) {
  const navigate = useNavigate();
  const [method, setMethod] = useState<ReviewMethod>('random');
  const [size, setSize] = useState('100');
  const action = useAction();
  const count = parseNumber(size);
  const wrong =
    count === null || !Number.isInteger(count) || count < 1 || count > 1000
      ? 'Enter a whole number from 1 to 1,000.'
      : null;
  return (
    <>
      <RadioField label="Which rows" value={method} onChange={setMethod} options={METHODS} />
      <NumberField
        label="How many rows"
        hint="You can stop at any time and go on later."
        value={size}
        error={wrong}
        onChange={setSize}
      />
      {action.problem && <ErrorState problem={action.problem} compact />}
      <div className="nx-row">
        <Button
          variant="primary"
          busy={action.busy}
          blockedReason={wrong ?? (version.row_count === 0 ? 'This version has no rows.' : null)}
          onClick={() =>
            void action.run(async () => {
              await unwrap(
                engine.POST('/api/v1/datasets/versions/{version_id}/review/samples', {
                  params: { path: { version_id: version.id } },
                  body: { method, size: count ?? 100 },
                }),
              );
              await navigate(`/datasets/versions/${version.id}/review`);
            })
          }
        >
          Start the review
        </Button>
        {onCancel && <Button onClick={onCancel}>Cancel</Button>}
      </div>
    </>
  );
}

function CurrentSample({ version, review }: { version: Version; review: Review }) {
  const navigate = useNavigate();
  const [adding, setAdding] = useState(false);
  const { sample } = review;
  const draft = version.state === 'draft';
  if (!sample) {
    return draft ? (
      <NewSample version={version} />
    ) : (
      <Notice tone="info">
        No row of this version was reviewed. Start a new draft from it to review its rows.
      </Notice>
    );
  }
  const items = sample.items.filter((item) => item.state !== 'gone');
  const left = items.filter((item) => isOpen(item.state)).length;
  const skipped = items.filter((item) => item.state === 'skipped').length;
  const name = METHODS.find((method) => method.value === sample.method)?.label.toLowerCase();
  return (
    <>
      <Progress
        label={`Sample: ${name}`}
        value={items.length === 0 ? 1 : (items.length - left) / items.length}
        detail={`${formatNumber(items.length - left)} of ${plural(items.length, 'row', 'rows')}${
          skipped > 0 ? `, ${formatNumber(skipped)} skipped` : ''
        }`}
      />
      {draft && (
        <div className="nx-row">
          <Button
            variant="primary"
            onClick={() => void navigate(`/datasets/versions/${version.id}/review`)}
          >
            {left === 0
              ? 'Look at the decisions'
              : left === items.length
                ? 'Start the review'
                : 'Go on with the review'}
          </Button>
          <Button aria-expanded={adding} onClick={() => setAdding((old) => !old)}>
            New sample
          </Button>
        </div>
      )}
      {adding && (
        <section className="nx-stack" aria-label="New sample">
          {left > 0 && (
            <p>
              It takes the place of the one above. Your{' '}
              {plural(items.length - left, 'decision', 'decisions')} stay.
            </p>
          )}
          <NewSample version={version} onCancel={() => setAdding(false)} />
        </section>
      )}
    </>
  );
}

const range = (share: Share) =>
  share.low === null || share.high === null
    ? '–'
    : share.reviewed === share.rows
      ? 'all rows reviewed'
      : `${formatShare(share.low)} to ${formatShare(share.high)}`;

function Categories({ review }: { review: Review }) {
  return (
    <div className="ds-scroll">
      <table className="ds-table">
        <caption className="nx-sr">Accepted share for each category</caption>
        <thead>
          <tr>
            <th scope="col">Category</th>
            <th scope="col">Rows</th>
            <th scope="col">Reviewed</th>
            <th scope="col">Accepted as written</th>
            <th scope="col">True share, at 95 %</th>
            <th scope="col">Still needed</th>
          </tr>
        </thead>
        <tbody>
          {review.categories.map((it) => (
            <tr key={it.category ?? ''}>
              <th scope="row">{it.category ?? 'No category'}</th>
              <td>{formatNumber(it.rows)}</td>
              <td>{formatNumber(it.reviewed)}</td>
              <td>
                {it.share === null
                  ? '–'
                  : `${formatShare(it.share)} (${formatNumber(it.accepted)})`}
              </td>
              <td>{range(it)}</td>
              <td>{it.needed === 0 ? 'enough' : `${formatNumber(it.needed)} more`}</td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

function WholeSet({ whole }: { whole: Share }) {
  if (whole.reviewed === 0) {
    return <p>No row of a random or balanced sample has a decision yet.</p>;
  }
  if (whole.share === null) {
    return (
      <Notice tone="info" title="Nothing can be said about the whole set yet">
        A category in the table has no reviewed row.
      </Notice>
    );
  }
  return (
    <>
      <p className="ds-big">
        <strong>{formatShare(whole.share)}</strong> accepted as written
      </p>
      <p>
        From {plural(whole.reviewed, 'reviewed row', 'reviewed rows')} of {formatNumber(whole.rows)}
        .
        {whole.reviewed < whole.rows &&
          ` The true share lies between ${formatShare(whole.low)} and ${formatShare(whole.high)}, at 95 %.`}
      </p>
      {whole.needed > 0 && (
        <Notice tone="warn" title="The sample is too small for a claim about the whole set">
          Review about {plural(whole.needed, 'more row', 'more rows')} from a random sample.
        </Notice>
      )}
    </>
  );
}

function Results({ review, onShowRejected }: { review: Review; onShowRejected: () => void }) {
  const { decisions, whole } = review;
  const count = (decisions.accept ?? 0) + (decisions.edit ?? 0) + (decisions.reject ?? 0);
  if (count === 0) return <p>Nobody has decided about a row yet.</p>;
  return (
    <>
      {whole ? (
        <WholeSet whole={whole} />
      ) : (
        <Notice tone="info" title="These decisions say nothing about the whole set">
          They come from doubtful rows, or from the rows of several experts. Start a random sample
          to know how good all rows are.
        </Notice>
      )}
      <KeyValueList
        items={[
          { label: 'Accepted', value: formatNumber(decisions.accept ?? 0) },
          { label: 'Edited', value: formatNumber(decisions.edit ?? 0) },
          { label: 'Rejected', value: formatNumber(decisions.reject ?? 0) },
          { label: 'Time for each row', value: formatDuration(review.seconds) },
        ]}
      />
      {review.old_rubric > 0 && (
        <Notice tone="info">
          {plural(review.old_rubric, 'decision was', 'decisions were')} made with an older version
          of the rubric. They still count, and are marked in the review.
        </Notice>
      )}
      {review.edited_waiting > 0 && (
        <Notice tone="info">
          {plural(review.edited_waiting, 'edited row waits', 'edited rows wait')} for the check
          against the passages.
        </Notice>
      )}
      {review.edited_rejected > 0 && (
        <Notice
          tone="warn"
          title={`The check rejected ${plural(review.edited_rejected, 'edited row', 'edited rows')}`}
          action={
            <Button size="small" onClick={onShowRejected}>
              Show rejected rows
            </Button>
          }
        >
          The new text says something that no passage supports.
        </Notice>
      )}
      {whole && <Categories review={review} />}
    </>
  );
}

function RubricForm(props: { version: Version; review: Review; onDone: (saved: boolean) => void }) {
  const { version, review, onDone } = props;
  const lines = (text: string) =>
    text
      .split('\n')
      .map((line) => line.trim())
      .filter(Boolean);
  const form = useForm({
    initial: { points: review.rubric.points.join('\n') },
    validate: (values) => {
      const points = lines(values.points);
      return {
        points:
          points.length === 0
            ? 'Write at least one point.'
            : points.length > 9
              ? `These are ${points.length} points. A rubric has at most nine.`
              : points.some((point) => point.length > 300)
                ? 'A point has at most 300 characters.'
                : null,
      };
    },
    onSubmit: async (values) => {
      await unwrap(
        engine.PUT('/api/v1/datasets/rubric', {
          body: {
            project_id: version.project_id,
            line_id: version.line_id,
            points: lines(values.points),
          },
        }),
      );
      announce('The rubric is saved.');
      onDone(true);
    },
  });
  return (
    <Form form={form} submitLabel="Save rubric" onCancel={() => onDone(false)}>
      <TextAreaField
        label="What a good row does"
        hint="One point in each line, at most nine. Earlier decisions keep the points that they were made with."
        rows={6}
        {...form.field('points')}
      />
    </Form>
  );
}

function Rubric(props: { version: Version; review: Review; onSaved: () => void }) {
  const { version, review, onSaved } = props;
  const [editing, setEditing] = useState(false);
  const { rubric } = review;
  return (
    <Card
      title="Rubric"
      actions={!editing && <Button onClick={() => setEditing(true)}>Change the rubric</Button>}
    >
      <div className="nx-stack">
        {editing ? (
          <RubricForm
            version={version}
            review={review}
            onDone={(saved) => {
              setEditing(false);
              if (saved) onSaved();
            }}
          />
        ) : (
          <>
            <ol className="ds-points">
              {rubric.points.map((point) => (
                <li key={point} dir="auto">
                  {point}
                </li>
              ))}
            </ol>
            <p>
              Version {rubric.version}, by {rubric.created_by}. It counts for every dataset of{' '}
              {version.line_id ? 'this model line' : 'this project that has no model line'}.
            </p>
          </>
        )}
      </div>
    </Card>
  );
}

export function ReviewTab(props: { details: VersionDetails; onShowRejected: () => void }) {
  const { version } = props.details;
  const review = useRequest(
    (signal) =>
      unwrap(
        engine.GET('/api/v1/datasets/versions/{version_id}/review', {
          params: { path: { version_id: version.id } },
          signal,
        }),
      ),
    [version.id],
  );
  return (
    <Load state={review} loadingLabel="Loading the review">
      {(found) => (
        <div className="nx-stack">
          <Card title="Review a sample">
            <div className="nx-stack">
              <p>Look at some rows yourself, and accept, edit or reject each one with a reason.</p>
              <CurrentSample version={version} review={found} />
            </div>
          </Card>
          <Card title="What the review says">
            <div className="nx-stack">
              <Results review={found} onShowRejected={props.onShowRejected} />
            </div>
          </Card>
          <SharedReview version={version} />
          <Rubric version={version} review={found} onSaved={review.reload} />
        </div>
      )}
    </Load>
  );
}
