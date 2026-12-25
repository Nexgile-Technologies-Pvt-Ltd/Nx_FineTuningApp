import {
  announce,
  Button,
  Card,
  type Column,
  DataTable,
  Dialog,
  EmptyState,
  ErrorState,
  formatDateTime,
  formatNumber,
  Load,
  Notice,
  PageHeader,
  plural,
  type Problem,
  StatusLabel,
  toProblem,
  useCursorRows,
  useRequest,
} from '@nexgile/ui';
import { useState } from 'react';
import { Link, useNavigate } from 'react-router';
import type { ScreenProps } from '../../app/feature';
import { useRights } from '../../app/rights';
import {
  type Added,
  beginWithout,
  decideSender,
  loadReview,
  loadRewrites,
  loadToReview,
  type Review,
  type Rewrite,
  type Sender,
  settleDataset,
  type ToReview,
  type VersionWithout,
} from './answers';
import { DatasetForm } from './DatasetForm';
import { useModelName } from './models';
import { addedInWords, OpinionLabel, RunLabel, whyUnusual, writtenInWords } from './opinionWords';
import { address, NoProject, projectOf } from './project';
import './traces.css';

const columns: Array<Column<ToReview>> = [
  {
    id: 'question',
    header: 'Question',
    cell: ({ trace }) => <span dir="auto">{trace.question || 'No text'}</span>,
    minWidth: 11,
    grow: 3,
  },
  {
    id: 'answer',
    header: 'First answer',
    cell: ({ trace }) => <span dir="auto">{trace.answer}</span>,
    minWidth: 10,
    grow: 3,
  },
  {
    id: 'opinion',
    header: 'Rating',
    cell: ({ trace }) => trace.opinion && <OpinionLabel opinion={trace.opinion} />,
    minWidth: 9,
  },
  {
    id: 'waiting',
    header: 'New answers',
    cell: ({ waiting }) => formatNumber(waiting),
    minWidth: 7,
    grow: 0,
    align: 'end',
  },
  { id: 'at', header: 'When', cell: ({ trace }) => formatDateTime(trace.at), minWidth: 12 },
];

/** What waits for a person: answers that people do not agree about, and new answers. */
export function ReviewScreen(props: ScreenProps) {
  const projectId = projectOf(props);
  return projectId ? <Waiting projectId={projectId} /> : <NoProject />;
}

function Waiting({ projectId }: { projectId: string }) {
  const navigate = useNavigate();
  const can = useRights();
  const mayBuild = can('build', projectId);
  const review = useRequest((signal) => loadReview(projectId, signal), [projectId]);
  const rows = useCursorRows<ToReview>((at) => loadToReview(projectId, at), [projectId]);
  const reload = () => {
    review.reload();
    rows.reload();
  };
  return (
    <div className="nx-stack">
      <PageHeader
        title="Review of answers"
        trail={<Link to={address('', projectId)}>Agent traces</Link>}
      >
        Answers that people do not agree about, and new answers that wait for a yes. A new answer
        goes into a dataset only after a person accepted it.
      </PageHeader>
      <Load state={review} loadingLabel="Loading the review">
        {(found) => (
          <Around review={found} projectId={projectId} mayBuild={mayBuild} onChanged={reload} />
        )}
      </Load>
      <DataTable
        label="Answers that wait for you"
        columns={columns}
        rows={rows}
        rowId={({ trace }) => trace.id}
        onOpenRow={({ trace }) =>
          navigate(`${address(`/items/${trace.id}`, projectId)}&from=review`)
        }
        whenEmpty={
          <EmptyState title="Nothing waits for you">
            Requests come here when people do not agree about an answer, or when a person or a
            teacher wrote a better one.
          </EmptyState>
        }
      />
      <Runs projectId={projectId} />
    </div>
  );
}

function Around(props: {
  review: Review;
  projectId: string;
  mayBuild: boolean;
  onChanged: () => void;
}) {
  const { review, projectId, mayBuild, onChanged } = props;
  const [adding, setAdding] = useState(false);
  const [added, setAdded] = useState<Added | null>(null);
  return (
    <>
      {added && (
        <Notice
          tone="good"
          title={addedInWords(added)}
          action={
            <Link to={`/datasets/versions/${added.version_id}?project=${projectId}`}>
              Open the dataset
            </Link>
          }
        />
      )}
      {review.ready > 0 && (
        <Notice
          tone="info"
          title={`${plural(review.ready, 'accepted answer is', 'accepted answers are')} in no dataset yet`}
          action={
            mayBuild && <Button onClick={() => setAdding(true)}>Put them into a dataset</Button>
          }
        />
      )}
      {review.left_in_datasets.map((it) => (
        <LeftBehind
          key={it.version_id}
          left={it}
          projectId={projectId}
          mayBuild={mayBuild}
          onChanged={onChanged}
        />
      ))}
      {review.senders.length > 0 && (
        <Senders
          senders={review.senders}
          projectId={projectId}
          mayBuild={mayBuild}
          onChanged={onChanged}
        />
      )}
      <Dialog open={adding} title="Put answers into a dataset" onClose={() => setAdding(false)}>
        <DatasetForm
          projectId={projectId}
          ready={review.ready}
          onCancel={() => setAdding(false)}
          onDone={(done) => {
            setAdding(false);
            setAdded(done);
            announce(addedInWords(done));
            onChanged();
          }}
        />
      </Dialog>
    </>
  );
}

/** Runs one decision at a time, and keeps what went wrong. */
function useDecision(onChanged: () => void) {
  const [busy, setBusy] = useState<string | null>(null);
  const [problem, setProblem] = useState<Problem | null>(null);
  async function run(name: string, decide: () => Promise<unknown>, said: string) {
    setBusy(name);
    setProblem(null);
    try {
      await decide();
      announce(said);
      onChanged();
    } catch (error) {
      setProblem(toProblem(error));
    }
    setBusy(null);
  }
  return { busy, problem, run };
}

function LeftBehind(props: {
  left: Review['left_in_datasets'][number];
  projectId: string;
  mayBuild: boolean;
  onChanged: () => void;
}) {
  const { left, projectId, mayBuild, onChanged } = props;
  const { busy, problem, run } = useDecision(onChanged);
  const [next, setNext] = useState<VersionWithout | null>(null);
  const version = `version ${left.number}`;
  return (
    <>
      <Notice
        tone="warn"
        title={`“${left.dataset_name}”, ${version}, still has ${plural(left.rows, 'row', 'rows')} of deleted traces`}
        action={
          mayBuild && (
            <div className="traces-buttons">
              {next === null && (
                <Button
                  busy={busy === 'next'}
                  onClick={() =>
                    void run(
                      'next',
                      async () => setNext(await beginWithout(projectId, left.version_id)),
                      'A new version begins without these rows.',
                    )
                  }
                >
                  Make a version without them
                </Button>
              )}
              <Button
                busy={busy === 'settle'}
                onClick={() =>
                  void run('settle', () => settleDataset(projectId, left.version_id), 'Saved.')
                }
              >
                I took care of it
              </Button>
            </div>
          )
        }
      >
        {next ? (
          <>
            <Link to={`/datasets/versions/${next.version_id}?project=${projectId}`}>
              Version {next.number}
            </Link>{' '}
            begins without them.{' '}
          </>
        ) : (
          `Deleted last on ${formatDateTime(left.last_at)}. `
        )}
        The rows stay in{' '}
        <Link to={`/datasets/versions/${left.version_id}?project=${projectId}`}>{version}</Link>{' '}
        until somebody deletes it. A model that learned from them does not forget them.
      </Notice>
      {problem && <ErrorState problem={problem} compact />}
    </>
  );
}

function Senders(props: {
  senders: readonly Sender[];
  projectId: string;
  mayBuild: boolean;
  onChanged: () => void;
}) {
  const { senders, projectId, mayBuild, onChanged } = props;
  const { busy, problem, run } = useDecision(onChanged);
  return (
    <Card title="Unusual feedback">
      <p className="nx-hint">
        False scores could spoil a model. This feedback was kept, and does not count until you say
        that it is honest.
      </p>
      {problem && <ErrorState problem={problem} compact />}
      <ul className="traces-views">
        {senders.map((it) => (
          <li key={it.id}>
            <div>
              <h3>
                <span dir="auto">{it.is_key ? `The key “${it.name}”` : it.name}</span>{' '}
                {it.counts ? (
                  <StatusLabel tone="good">Counts</StatusLabel>
                ) : (
                  <StatusLabel tone={it.counts === null ? 'warn' : 'quiet'}>
                    {it.counts === null ? 'Does not count yet' : 'Does not count'}
                  </StatusLabel>
                )}
              </h3>
              <p>{whyUnusual(it)}</p>
              <p className="nx-hint">
                Noticed on {formatDateTime(it.unusual_at)}
                {it.decided_by && it.decided_at
                  ? `. ${it.decided_by} decided on ${formatDateTime(it.decided_at)}`
                  : ''}
              </p>
            </div>
            {mayBuild && (
              <div className="traces-buttons">
                {it.counts !== true && (
                  <Button
                    size="small"
                    busy={busy === `yes-${it.id}`}
                    aria-label={`Count the feedback of ${it.name}`}
                    onClick={() =>
                      void run(
                        `yes-${it.id}`,
                        () => decideSender(projectId, it.id, true),
                        'This feedback counts now.',
                      )
                    }
                  >
                    Count it
                  </Button>
                )}
                {it.counts !== false && (
                  <Button
                    size="small"
                    busy={busy === `no-${it.id}`}
                    aria-label={`Do not count the feedback of ${it.name}`}
                    onClick={() =>
                      void run(
                        `no-${it.id}`,
                        () => decideSender(projectId, it.id, false),
                        'This feedback does not count.',
                      )
                    }
                  >
                    Do not count it
                  </Button>
                )}
              </div>
            )}
          </li>
        ))}
      </ul>
    </Card>
  );
}

function Runs({ projectId }: { projectId: string }) {
  const runs = useRequest((signal) => loadRewrites(projectId, signal), [projectId]);
  const isEmpty = runs.status === 'ready' && runs.data.length === 0;
  const modelName = useModelName(projectId, runs.status === 'ready' && !isEmpty);
  if (isEmpty) return null;
  return (
    <Card title="Answers that teachers wrote">
      <Load state={runs} loadingLabel="Loading what teachers wrote">
        {(found) => (
          <ul className="traces-views">
            {found.map((it) => (
              <li key={it.id}>
                <div>
                  <Link to={address(`/rewrites/${it.id}`, projectId)}>
                    {modelName(it.teacher_id)}, {formatDateTime(it.made_at)}
                  </Link>
                  <p className="nx-hint">{inShort(it)}</p>
                </div>
                <RunLabel state={it.state} />
              </li>
            ))}
          </ul>
        )}
      </Load>
    </Card>
  );
}

const inShort = (run: Rewrite) =>
  run.state === 'running'
    ? `${formatNumber(run.done)} of ${plural(run.total, 'request', 'requests')} done`
    : writtenInWords(run.outcomes);
