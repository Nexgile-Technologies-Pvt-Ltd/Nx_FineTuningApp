/** The rows that wait for one expert, one after the other. Nobody sees what a colleague said first. */
import { unwrap } from '@nexgile/api-client';
import {
  announce,
  Card,
  EmptyState,
  formatDateTime,
  formatNumber,
  Load,
  PageHeader,
  plural,
  StatusLabel,
  useRequest,
} from '@nexgile/ui';
import { useState } from 'react';
import { Link } from 'react-router';
import { engine } from '../../app/engine';
import type { ScreenProps } from '../../app/feature';
import { type SharedRow, type SharedTask, useAction } from './api';
import './datasets.css';
import { ReviewRow } from './ReviewRow';

function Answers({ answers }: { answers: SharedRow['answers'] }) {
  return (
    <Card title="What the experts said">
      <ul className="nx-stack ds-plain">
        {answers.map((it, index) => (
          // The order never changes, and an answer has no ID, because nobody should know whose it is.
          <li key={index} className="nx-stack">
            <div className="nx-row">
              <strong>Expert {index + 1}</strong>
              {it.decision === 'accept' ? (
                <StatusLabel tone="good">Good as it is</StatusLabel>
              ) : (
                <StatusLabel tone="bad">Not good</StatusLabel>
              )}
            </div>
            {it.points.length > 0 && <div dir="auto">Not met: {it.points.join(' ')}</div>}
            {it.comment && <p dir="auto">{it.comment}</p>}
          </li>
        ))}
      </ul>
    </Card>
  );
}

function OneRow(props: {
  versionId: string;
  task: SharedTask;
  onSent: (said: string) => void;
  onMove: (by: -1 | 1) => void;
}) {
  const { versionId, task, onSent, onMove } = props;
  const action = useAction();
  const path = { version_id: versionId, row_id: task.row_id };
  const row = useRequest(
    (signal) =>
      unwrap(
        engine.GET('/api/v1/datasets/versions/{version_id}/shared-review/rows/{row_id}', {
          params: { path },
          signal,
        }),
      ),
    [versionId, task.row_id],
  );
  return (
    <Load state={row} loadingLabel="Loading the row">
      {(found) => (
        <>
          <ReviewRow
            label={task.decides ? 'Row to decide about' : 'Row to judge'}
            details={found.details}
            points={found.rubric.points}
            busy={action.busy}
            problem={action.problem}
            canEdit={task.decides}
            onMove={onMove}
            onDecide={(decision, said, texts) =>
              void action.run(async () => {
                if (task.decides) {
                  await unwrap(
                    engine.PUT(
                      '/api/v1/datasets/versions/{version_id}/shared-review/rows/{row_id}/decision',
                      { params: { path }, body: { decision, ...said, ...texts } },
                    ),
                  );
                  onSent('Your decision is saved.');
                } else {
                  await unwrap(
                    engine.PUT(
                      '/api/v1/datasets/versions/{version_id}/shared-review/rows/{row_id}/answer',
                      { params: { path }, body: { decision, ...said } },
                    ),
                  );
                  onSent('Your answer is saved.');
                }
              })
            }
          >
            {task.decides && <Answers answers={found.answers} />}
          </ReviewRow>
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
  );
}

function Waiting(props: { versionId: string; tasks: readonly SharedTask[]; answered: number }) {
  const { versionId } = props;
  const [tasks, setTasks] = useState(props.tasks);
  const [answered, setAnswered] = useState(props.answered);
  const [place, setPlace] = useState(0);
  const task = tasks[Math.min(place, tasks.length - 1)];
  if (!task) {
    return (
      <EmptyState title="Nothing waits for you here">
        {answered > 0 && `You have judged ${plural(answered, 'row', 'rows')}. `}
        <Link to={`/datasets/versions/${versionId}?part=review`}>See how far the others are</Link>
      </EmptyState>
    );
  }
  const at = tasks.indexOf(task);
  return (
    <>
      <div className="nx-row">
        <strong>
          Row {formatNumber(at + 1)} of {formatNumber(tasks.length)}
        </strong>
        <span>{plural(answered, 'answer', 'answers')} so far</span>
        {task.decides && <StatusLabel tone="info">The experts disagree</StatusLabel>}
        {task.due_at && <span>Until {formatDateTime(task.due_at)}</span>}
        {task.late && <StatusLabel tone="warn">Late</StatusLabel>}
      </div>
      {task.late && (
        <p className="nx-hint">
          You can still answer, as long as the row has not gone to somebody else.
        </p>
      )}
      <OneRow
        // A new row starts without the form and the clock of the one before.
        key={`${task.row_id} ${task.decides}`}
        versionId={versionId}
        task={task}
        onSent={(said) => {
          announce(said);
          setTasks(tasks.filter((it) => it !== task));
          setPlace(at);
          if (!task.decides) setAnswered(answered + 1);
        }}
        onMove={(by) => setPlace(Math.min(tasks.length - 1, Math.max(0, at + by)))}
      />
    </>
  );
}

export function SharedReviewScreen({ params }: ScreenProps) {
  const id = params.id ?? '';
  const mine = useRequest(
    (signal) =>
      unwrap(
        engine.GET('/api/v1/datasets/versions/{version_id}/shared-review/tasks', {
          params: { path: { version_id: id } },
          signal,
        }),
      ),
    [id],
  );
  return (
    <div className="nx-stack">
      <PageHeader
        title="Your rows"
        trail={<Link to={`/datasets/versions/${id}?part=review`}>Dataset version</Link>}
      >
        Say if each row is good as it is written. Other experts judge the same rows, and nobody sees
        an answer before all of them are there. An answer cannot be changed afterwards.
      </PageHeader>
      <Load state={mine} loadingLabel="Loading your rows">
        {(found) => <Waiting versionId={id} tasks={found.tasks} answered={found.answered} />}
      </Load>
    </div>
  );
}
