/** The training in which the student writes and the teacher scores: does the student come closer,
 * does it fall into loops, and which part of the GPU time is the teacher's? (DST-8, DST-9) */
import { unwrap } from '@nexgile/api-client';
import {
  Card,
  type Column,
  DataTable,
  formatDuration,
  formatNumber,
  formatShare,
  KeyValueList,
  Load,
  Notice,
  Progress,
  plural,
  useRequest,
} from '@nexgile/ui';
import { Chart } from '@nexgile/ui/charts';
import { Link } from 'react-router';
import { engine } from '../../app/engine';
import { ChartsOfVersion } from '../../app/evidence';
import { useLiveReload } from '../../app/live';
import { useFirstOpenPath } from '../../app/open-paths';
import { type AnswersView, type Run, type Scoring, useNextStep, useRefresh } from './data';
import { followsChart } from './follows';
import { partInWords } from './words';
import { WhatNow } from './WhatNow';

export function TrainingPart({ run, onChanged }: { run: Run; onChanged: () => void }) {
  const params = { path: { run_id: run.id } };
  const loaded = useRequest(
    async (signal) => {
      const [answers, scoring] = await Promise.all([
        unwrap(engine.GET('/api/v1/distill/runs/{run_id}/answers', { params, signal })),
        unwrap(engine.GET('/api/v1/distill/runs/{run_id}/scoring', { params, signal })),
      ]);
      return { answers, scoring };
    },
    [run.id],
  );
  useNextStep(run, loaded.reload);
  useLiveReload(['distill.run', 'training.run'], loaded.reload);
  useRefresh(run.state === 'running' && run.step === 'training', loaded.reload);
  return (
    <Card title="Training with the teacher">
      <Load state={loaded} loadingLabel="Loading the training">
        {({ answers, scoring }) => (
          <div className="nx-stack">
            <WhatNow run={run} answers={answers} onChanged={onChanged} />
            {scoring ? (
              <Details run={run} scoring={scoring} />
            ) : (
              <p>The student has not started to write yet.</p>
            )}
            <Facts run={run} rows={answers.rows} />
          </div>
        )}
      </Load>
    </Card>
  );
}

function Details({ run, scoring }: { run: Run; scoring: Scoring }) {
  const { step, total_steps: total, time } = scoring;
  const loops = [...scoring.steps, ...scoring.checks]
    .toSorted((a, b) => a.step - b.step)
    .findLast((it) => it.repeats !== null);
  return (
    <>
      {scoring.training_state === 'paused' && (
        <Notice tone="warn" title={scoring.reason ?? 'The training is paused'}>
          {scoring.next_step ?? 'Resume it on the page of the training run.'}
        </Notice>
      )}
      {scoring.stopped_in_loops && (
        <Notice tone="warn" title="The training ended early, because the student fell into loops">
          More than half of its last answers repeated the same words.{' '}
          {scoring.result_step === null
            ? 'No earlier student could be kept. Try a lower learning rate, or a shorter longest answer.'
            : `The student of step ${formatNumber(scoring.result_step)}, from before that, was kept.`}
        </Notice>
      )}
      <Progress
        label="Steps of the training"
        value={total ? step / total : null}
        detail={
          total ? `${formatNumber(step)} of ${formatNumber(total)}` : plural(step, 'step', 'steps')
        }
      />
      {scoring.steps.some((it) => it.same !== null) && (
        <ChartsOfVersion versionId={run.version_id}>
          <Chart chart={followsChart} data={{ run, scoring }} />
        </ChartsOfVersion>
      )}
      {loops && loops.repeats !== null && (
        <p>
          At step {formatNumber(loops.step)}, {formatShare(loops.repeats)} of the answers ended in a
          loop. The training stops by itself when it is more than half of them.
        </p>
      )}
      {scoring.teachers.length > 1 && <OneAfterTheOther teachers={scoring.teachers} />}
      {time && <GpuTime run={run} time={time} />}
    </>
  );
}

type ScoringTeacher = Scoring['teachers'][number];

/** Several teachers never need the memory at the same time, because each has its own stage. */
function OneAfterTheOther({ teachers }: { teachers: readonly ScoringTeacher[] }) {
  const versions = useFirstOpenPath()('/datasets/versions/:id') !== null;
  const columns: Column<ScoringTeacher>[] = [
    {
      id: 'name',
      header: 'Teacher',
      minWidth: 11,
      grow: 2,
      cell: (it) => (
        <>
          <strong>{it.name}</strong>
          <div className="nx-hint">For {partInWords(it)}</div>
        </>
      ),
    },
    {
      id: 'questions',
      header: 'Questions',
      align: 'end',
      minWidth: 6,
      cell: (it) => formatNumber(it.questions),
    },
    {
      id: 'steps',
      header: 'Steps',
      minWidth: 7,
      cell: (it) =>
        it.first_step === null || it.last_step === null
          ? 'not yet'
          : `${formatNumber(it.first_step)} to ${formatNumber(it.last_step)}`,
    },
    {
      id: 'same',
      header: 'Same next word at its last step',
      align: 'end',
      minWidth: 8,
      cell: (it) => (it.same === null ? 'no data' : formatShare(it.same)),
    },
    {
      id: 'time',
      header: 'Time it scored',
      align: 'end',
      minWidth: 6,
      cell: (it) => (it.seconds === null ? 'no data' : formatDuration(it.seconds)),
    },
  ];
  if (versions)
    columns.push({
      id: 'dataset',
      header: 'Dataset',
      minWidth: 7,
      cell: (it) =>
        it.dataset_version_id && (
          <Link
            to={`/datasets/versions/${it.dataset_version_id}`}
            aria-label={`Open the questions for ${it.name}`}
          >
            Open the questions
          </Link>
        ),
    });
  return (
    <DataTable
      label="Teachers, one after the other"
      layout="fit"
      columns={columns}
      rows={teachers}
      rowId={(it) => it.name}
    />
  );
}

type Time = NonNullable<Scoring['time']>;

interface TimeRow {
  id: 'teacher' | 'student' | 'total';
  who: string;
  what: string;
  seconds: number;
}

function GpuTime({ run, time }: { run: Run; time: Time }) {
  const all = time.teacher_seconds + time.student_seconds;
  const onGpu = time.gpus > 0;
  const rows: TimeRow[] = [
    {
      id: 'teacher',
      who: `${run.teachers.length > 1 ? 'Teachers' : 'Teacher'}, ${run.teacher_name}`,
      what: 'Reads the answers and scores each word',
      seconds: time.teacher_seconds,
    },
    {
      id: 'student',
      who: `Student, ${run.student_name}`,
      what: 'Writes the answers and learns, with the checks and saved steps',
      seconds: time.student_seconds,
    },
    {
      id: 'total',
      who: 'Together',
      what: time.is_final ? 'The whole training' : 'So far',
      seconds: all,
    },
  ];
  const columns: Column<TimeRow>[] = [
    {
      id: 'who',
      header: 'Model',
      minWidth: 12,
      grow: 3,
      cell: (it) => (
        <>
          {it.id === 'total' ? <strong>{it.who}</strong> : it.who}
          <div className="nx-hint">{it.what}</div>
        </>
      ),
    },
    {
      id: 'time',
      header: onGpu ? 'GPU time' : 'Working time',
      align: 'end',
      minWidth: 7,
      cell: (it) => formatDuration(it.seconds * Math.max(time.gpus, 1)),
    },
    {
      id: 'share',
      header: 'Share',
      align: 'end',
      minWidth: 5,
      cell: (it) => (all > 0 ? formatShare(it.seconds / all) : 'no data'),
    },
  ];
  return (
    <>
      <DataTable
        label={onGpu ? 'GPU time of the teacher and the student' : 'Time of both models'}
        layout="fit"
        columns={columns}
        rows={rows}
        rowId={(it) => it.id}
      />
      <p className="nx-hint">
        {onGpu
          ? run.teachers.length > 1
            ? 'One teacher at a time is in the memory of the GPU, together with the student. This says who worked.'
            : 'Both stay in the memory of the GPU all the time. This says who worked.'
          : 'This training runs on the processor, without a GPU.'}
      </p>
    </>
  );
}

function Facts({ run, rows }: { run: Run; rows: AnswersView['rows'] }) {
  const openPath = useFirstOpenPath();
  const compare = openPath('/projects/lines/:id') && run.version_id !== null;
  return (
    <>
      {rows && (
        <KeyValueList
          items={[
            {
              label: 'In the dataset',
              value: `${plural(rows.questions, 'question', 'questions')} without answers${rows.validation_rows > 0 ? `, ${formatNumber(rows.validation_rows)} of them for the checks` : ''}`,
            },
            ...(rows.questions_in_test_data > 0
              ? [
                  {
                    label: 'Left out',
                    value: `${plural(rows.questions_in_test_data, 'question', 'questions')}, because the test set asks the same`,
                  },
                ]
              : []),
          ]}
        />
      )}
      <div className="ds-actions">
        {run.dataset_version_id !== null && openPath('/datasets/versions/:id') && (
          <Link to={`/datasets/versions/${run.dataset_version_id}`}>Open the dataset version</Link>
        )}
        {run.training_run_id !== null && openPath('/training/runs/:id') && (
          <Link to={`/training/runs/${run.training_run_id}`}>Open the training run</Link>
        )}
        {compare && (
          <Link
            to={`/projects/lines/${run.line_id}?project=${run.project_id}&view=compare&distil=${run.id}`}
          >
            See where the student follows its teacher
          </Link>
        )}
      </div>
    </>
  );
}
