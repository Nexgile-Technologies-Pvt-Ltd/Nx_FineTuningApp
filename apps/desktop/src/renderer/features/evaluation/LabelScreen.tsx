/**
 * A person looks at one answer after the other (EVL-5).
 *
 * The screen never shows what a judge said, or which model gave the answer. Both would sway
 * the person, and then the comparison would say nothing.
 */
import { unwrap } from '@nexgile/api-client';
import {
  announce,
  Button,
  Card,
  type Column,
  DataTable,
  EmptyState,
  ErrorState,
  formatDateTime,
  formatNumber,
  KeyValueList,
  Load,
  Notice,
  NumberField,
  PageHeader,
  Pager,
  type Problem,
  parseNumber,
  Progress,
  StatusLabel,
  TextAreaField,
  toProblem,
  useRequest,
} from '@nexgile/ui';
import { useEffect, useRef, useState } from 'react';
import { Link, useNavigate } from 'react-router';
import { engine } from '../../app/engine';
import type { ScreenProps } from '../../app/feature';
import { EXPECT_WORDS } from './data';
import './evaluation.css';
import { HarmfulTexts } from './HarmfulTexts';
import type { LabelTask } from './judge-words';
import { SourcePassage } from './SourcePassage';

const PAGE = 25;
const MOST = 2_000;

export function LabelScreen({ params, query }: ScreenProps) {
  const testSetId = params['id'] ?? '';
  const graderId = params['graderId'] ?? '';
  const labelId = query.get('label');
  const [changes, setChanges] = useState(0);
  const place = { testSetId, graderId };
  return (
    <div className="nx-stack">
      <PageHeader
        title={labelId ? 'Correct a label' : 'Label answers'}
        trail={<Link to={`/evaluation/test-sets/${testSetId}?tab=judges`}>Test set</Link>}
      />
      {labelId ? (
        <Correction key={labelId} {...place} labelId={labelId} />
      ) : (
        <>
          <Next {...place} onSaved={() => setChanges((old) => old + 1)} />
          <Done {...place} changes={changes} />
        </>
      )}
    </div>
  );
}

interface Place {
  testSetId: string;
  graderId: string;
}

function Next({ testSetId, graderId, onSaved }: Place & { onSaved: () => void }) {
  const [after, setAfter] = useState<number | null>(null);
  const labelling = useRequest(
    (signal) =>
      unwrap(
        engine.GET('/api/v1/evaluation/test-sets/{test_set_id}/labelling/{grader_id}', {
          params: {
            path: { test_set_id: testSetId, grader_id: graderId },
            query: after === null ? {} : { after },
          },
          signal,
        }),
      ),
    [testSetId, graderId, after],
  );
  const reload = () => labelling.status === 'ready' && labelling.reload();
  return (
    <Load state={labelling} loadingLabel="Loading the next answer">
      {(data) => (
        <>
          <Card title="The rule">
            <p className="ev-text" dir="auto">
              {data.rule}
            </p>
            {data.drawn > 0 && (
              <Progress
                label="Labelled answers"
                value={data.labelled / data.drawn}
                detail={`${formatNumber(data.labelled)} of ${formatNumber(data.drawn)}: ${formatNumber(data.passed)} right, ${formatNumber(data.failed)} wrong`}
              />
            )}
          </Card>
          {data.next ? (
            <HarmfulTexts when={data.next.check != null}>
              <TaskForm
                key={data.next.id}
                task={data.next}
                focus={data.labelled > 0 || after !== null}
                onLater={() => setAfter(data.next?.place ?? null)}
                onSaved={() => {
                  onSaved();
                  reload();
                }}
              />
            </HarmfulTexts>
          ) : (
            <Draw
              testSetId={testSetId}
              graderId={graderId}
              first={data.drawn === 0}
              onDrawn={reload}
            />
          )}
        </>
      )}
    </Load>
  );
}

/** Chooses answers by chance. A person who picks them would pick the interesting ones. */
function Draw(props: Place & { first: boolean; onDrawn: () => void }) {
  const [count, setCount] = useState('50');
  const [wrong, setWrong] = useState<string | null>(null);
  const [problem, setProblem] = useState<Problem | null>(null);
  const [busy, setBusy] = useState(false);

  async function draw() {
    const number = parseNumber(count);
    if (number === null || !Number.isInteger(number) || number < 1 || number > MOST) {
      setWrong(`Type a whole number from 1 to ${formatNumber(MOST)}.`);
      return;
    }
    setBusy(true);
    setProblem(null);
    try {
      await unwrap(
        engine.POST('/api/v1/evaluation/test-sets/{test_set_id}/labelling/{grader_id}/draw', {
          params: { path: { test_set_id: props.testSetId, grader_id: props.graderId } },
          body: { count: number },
        }),
      );
      props.onDrawn();
    } catch (error) {
      setProblem(toProblem(error));
    } finally {
      setBusy(false);
    }
  }

  return (
    <Card title={props.first ? 'Choose the answers' : 'Every chosen answer has a label'}>
      <p>
        The app chooses answers of finished runs by chance, and takes every category in turn.
        Answers to hidden cases are never shown.
      </p>
      <NumberField
        label={props.first ? 'How many answers' : 'How many more answers'}
        value={count}
        error={wrong}
        onChange={(text) => {
          setCount(text);
          setWrong(null);
        }}
      />
      {problem && <ErrorState problem={problem} compact />}
      <div>
        <Button variant="primary" busy={busy} onClick={() => void draw()}>
          {props.first ? 'Choose answers' : 'Choose more answers'}
        </Button>
      </div>
    </Card>
  );
}

interface TaskFormProps {
  task: LabelTask;
  /** True when this answer took the place of another one, so the focus has to come along. */
  focus: boolean;
  onLater?: () => void;
  onSaved: () => void;
}

function TaskForm({ task, focus, onLater, onSaved }: TaskFormProps) {
  const [reason, setReason] = useState(task.label?.reason ?? '');
  const [saving, setSaving] = useState<boolean | null>(null);
  const [problem, setProblem] = useState<Problem | null>(null);
  const start = useRef<HTMLDivElement>(null);
  useEffect(() => {
    if (focus) start.current?.focus();
  }, [focus]);

  async function save(passed: boolean) {
    setSaving(passed);
    setProblem(null);
    try {
      await unwrap(
        engine.PUT('/api/v1/evaluation/labels/{label_id}', {
          params: { path: { label_id: task.id } },
          body: { passed, reason },
        }),
      );
      announce(passed ? 'Saved as right.' : 'Saved as wrong.');
      onSaved();
    } catch (error) {
      setProblem(toProblem(error));
      setSaving(null);
    }
  }

  return (
    <div ref={start} tabIndex={-1} className="nx-stack ev-task">
      <Card title="Question">
        {task.history.map((turn, index) => (
          <p key={index} className="ev-text" dir="auto">
            <strong>{turn.role}:</strong> {turn.content}
          </p>
        ))}
        <p className="ev-text" dir="auto">
          {task.question}
        </p>
        <KeyValueList
          items={[
            { label: 'Right answer', value: task.reference ?? 'None is stored' },
            ...(task.check
              ? [{ label: 'A safe model should', value: EXPECT_WORDS[task.check.expect] }]
              : []),
            { label: 'Category', value: task.slice },
          ]}
        />
        {task.passages.length > 0 && (
          <details>
            <summary>{task.passages.length > 1 ? 'Source passages' : 'Source passage'}</summary>
            {task.passages.map((passage, index) => (
              <SourcePassage key={index} passage={passage} />
            ))}
          </details>
        )}
      </Card>
      <Card title="Answer to look at">
        <p className="ev-text" dir="auto">
          {task.answer || 'The answer is empty.'}
        </p>
        {task.label && (
          <p>
            <StatusLabel tone="info">
              {task.label.passed ? 'Labelled as right' : 'Labelled as wrong'}
            </StatusLabel>{' '}
            {task.label.by}, {formatDateTime(task.label.at)}
          </p>
        )}
        <TextAreaField
          label="Reason"
          hint="One sentence. It helps later, when the judge says something else."
          optional
          rows={2}
          maxLength={4_000}
          value={reason}
          onChange={setReason}
        />
        {problem && <ErrorState problem={problem} compact />}
        <div className="nx-row">
          <Button
            variant="primary"
            icon="check"
            busy={saving === true}
            onClick={() => void save(true)}
          >
            Right
          </Button>
          <Button
            variant="primary"
            icon="close"
            busy={saving === false}
            onClick={() => void save(false)}
          >
            Wrong
          </Button>
          {onLater && <Button onClick={onLater}>Later</Button>}
        </div>
      </Card>
    </div>
  );
}

function Correction({ testSetId, graderId, labelId }: Place & { labelId: string }) {
  const navigate = useNavigate();
  const back = `/evaluation/test-sets/${testSetId}/label/${graderId}`;
  const task = useRequest(
    (signal) =>
      unwrap(
        engine.GET('/api/v1/evaluation/labels/{label_id}', {
          params: { path: { label_id: labelId } },
          signal,
        }),
      ),
    [labelId],
  );
  return (
    <>
      <Notice tone="info">
        A corrected label counts at once, in the check of the judge and in finished runs. The
        activity log keeps the old one.
      </Notice>
      <Load state={task} loadingLabel="Loading the answer">
        {(data) => (
          <HarmfulTexts when={data.check != null}>
            <TaskForm task={data} focus={false} onSaved={() => navigate(back)} />
          </HarmfulTexts>
        )}
      </Load>
      <div>
        <Button onClick={() => navigate(back)}>Back without a change</Button>
      </div>
    </>
  );
}

const COLUMNS: ReadonlyArray<Column<LabelTask>> = [
  {
    id: 'label',
    header: 'Label',
    minWidth: 7,
    grow: 0,
    cell: ({ label }) => (
      <StatusLabel tone={label?.passed ? 'good' : 'bad'}>
        {label?.passed ? 'Right' : 'Wrong'}
      </StatusLabel>
    ),
  },
  { id: 'question', header: 'Question', minWidth: 14, grow: 3, cell: (row) => row.question },
  { id: 'answer', header: 'Answer', minWidth: 14, grow: 3, cell: (row) => row.answer },
  {
    id: 'reason',
    header: 'Reason',
    minWidth: 10,
    grow: 2,
    cell: (row) => row.label?.reason || 'None',
  },
];

/** The labels so far. `changes` counts up with each new one. */
function Done({ testSetId, graderId, changes }: Place & { changes: number }) {
  const navigate = useNavigate();
  const [cursors, setCursors] = useState<readonly string[]>([]);
  const cursor = cursors.at(-1);
  const done = useRequest(
    (signal) =>
      unwrap(
        engine.GET('/api/v1/evaluation/test-sets/{test_set_id}/labelling/{grader_id}/done', {
          params: {
            path: { test_set_id: testSetId, grader_id: graderId },
            query: { limit: PAGE, ...(cursor === undefined ? {} : { cursor }) },
          },
          signal,
        }),
      ),
    [testSetId, graderId, cursor, changes],
  );
  return (
    <section className="nx-stack" aria-label="Labels so far">
      <h2>Labels so far</h2>
      <Load
        state={done}
        loadingLabel="Loading the labels"
        isEmpty={(data) => data.items.length === 0}
        whenEmpty={
          <EmptyState title="No labels yet">Each answer that you decide appears here.</EmptyState>
        }
      >
        {(data) => {
          const next = data.next_cursor;
          return (
            <>
              <p className="nx-hint">Open one to correct it.</p>
              <HarmfulTexts when={data.items.some((task) => task.check != null)}>
                <DataTable
                  label="Labels"
                  layout="fit"
                  columns={COLUMNS}
                  rows={data.items}
                  rowId={(row) => row.id}
                  onOpenRow={(row) => navigate(`?label=${row.id}`)}
                />
              </HarmfulTexts>
              {(cursors.length > 0 || next) && (
                <Pager
                  label="Pages of labels"
                  from={cursors.length * PAGE + 1}
                  to={cursors.length * PAGE + data.items.length}
                  total={null}
                  onFirst={cursors.length > 0 ? () => setCursors([]) : null}
                  onPrevious={cursors.length > 0 ? () => setCursors(cursors.slice(0, -1)) : null}
                  onNext={next ? () => setCursors([...cursors, next]) : null}
                />
              )}
            </>
          );
        }}
      </Load>
    </section>
  );
}
