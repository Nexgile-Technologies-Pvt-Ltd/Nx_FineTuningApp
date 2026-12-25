/** Review one row after the other. Every step has a key, so that nobody needs the mouse. */
import { unwrap } from '@nexgile/api-client';
import {
  announce,
  Button,
  EmptyState,
  formatNumber,
  Load,
  Notice,
  PageHeader,
  plural,
  StatusLabel,
  useRequest,
} from '@nexgile/ui';
import { useState } from 'react';
import { Link } from 'react-router';
import { engine } from '../../app/engine';
import type { ScreenProps } from '../../app/feature';
import { type Decision, type Review, type ReviewHint, type ReviewItem, useAction } from './api';
import './datasets.css';
import { ReviewLabel } from './labels';
import { ReviewRow } from './ReviewRow';
import { ReviewNote } from './RowPanel';

const DECIDED: Record<Decision, ReviewItem['state']> = {
  accept: 'accepted',
  edit: 'edited',
  reject: 'rejected',
};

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
  const action = useAction();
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
  return (
    <Load state={details} loadingLabel="Loading the row">
      {(data) => (
        <ReviewRow
          label="Row to review"
          details={data}
          points={points}
          busy={action.busy}
          problem={action.problem}
          onMove={onMove}
          onDecide={(decision, said, texts) =>
            void action.run(async () => {
              const { hint } = await unwrap(
                engine.PUT('/api/v1/datasets/versions/{version_id}/review/rows/{row_id}', {
                  params: { path },
                  body: { decision, ...said, ...texts },
                }),
              );
              onDecided(decision, hint);
            })
          }
          onSkip={() =>
            void action.run(async () => {
              await unwrap(
                engine.PUT(
                  '/api/v1/datasets/versions/{version_id}/review/samples/{sample_id}/skipped/{row_id}',
                  { params: { path: { ...path, sample_id: sampleId } } },
                ),
              );
              onSkipped();
            })
          }
        >
          {data.review && <ReviewNote review={data.review} />}
        </ReviewRow>
      )}
    </Load>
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
