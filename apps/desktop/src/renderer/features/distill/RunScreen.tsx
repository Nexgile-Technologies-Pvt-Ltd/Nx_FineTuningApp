/** One distillation: the step it is at, what it waits for, and what was estimated. */
import { unwrap } from '@nexgile/api-client';
import {
  Button,
  Card,
  CodeView,
  ConfirmDialog,
  Dialog,
  formatDateTime,
  JobStatusLabel,
  Load,
  Notice,
  PageHeader,
  SampleDataNotice,
  StatusLabel,
  useRequest,
} from '@nexgile/ui';
import { useState } from 'react';
import { Link } from 'react-router';
import { engine } from '../../app/engine';
import type { ScreenProps } from '../../app/feature';
import { useLiveReload } from '../../app/live';
import { AnswersPart } from './AnswersPart';
import { placeOf, type Run } from './data';
import { EstimateView } from './PlanView';
import { ReportPart } from './ReportPart';
import { TeachersOfRun } from './TeachersTable';
import { TestPart } from './TestPart';
import { TrainingPart } from './TrainingPart';
import { promptsInWords, stepsOf } from './words';
import './distill.css';

const ENDED: ReadonlySet<Run['state']> = new Set(['succeeded', 'failed', 'cancelled']);

const SAID_BY_THE_TEST: ReadonlySet<string> = new Set([
  'student_good_enough',
  'teacher_fails',
  'gap_too_small',
  'not_enough_cases',
  'some_categories',
  'incomplete',
]);

export function RunScreen({ params }: ScreenProps) {
  const id = params.id ?? '';
  const run = useRequest(
    (signal) =>
      unwrap(
        engine.GET('/api/v1/distill/runs/{run_id}', { params: { path: { run_id: id } }, signal }),
      ),
    [id],
  );
  useLiveReload(['distill.run'], run.reload);
  return (
    <Load state={run} loadingLabel="Loading the distillation">
      {(data) => <Details run={data} onChanged={run.reload} />}
    </Load>
  );
}

function Details({ run, onChanged }: { run: Run; onChanged: () => void }) {
  const [open, setOpen] = useState<'file' | 'cancel' | null>(null);
  const scores = run.method === 'on_policy';
  const repairs = run.repairs_run_id;
  const several = run.teachers.length > 1;
  const tone = run.state === 'failed' ? 'bad' : run.state === 'paused' ? 'warn' : 'info';
  return (
    <div className="nx-stack">
      <PageHeader
        title={run.name}
        trail={<Link to={`/distill?${placeOf(run.project_id, run.line_id)}`}>Distillation</Link>}
        actions={
          <>
            <Button variant="quiet" icon="document" onClick={() => setOpen('file')}>
              Show the run file
            </Button>
            {!ENDED.has(run.state) && <Button onClick={() => setOpen('cancel')}>Cancel</Button>}
          </>
        }
      >
        {repairs !== null
          ? `A tuned ${run.student_name} learns general skills from the model before any tuning, with ${promptsInWords(run.prompts)}.`
          : scores
            ? `${run.student_name} answers ${promptsInWords(run.prompts)}, and ${run.teacher_name} ${several ? 'score' : 'scores'} each word.`
            : `${run.student_name} learns from ${run.teacher_name}, with ${promptsInWords(run.prompts)}.`}{' '}
        Started {formatDateTime(run.created_at)}.
      </PageHeader>
      {repairs !== null && (
        <p>
          <Link to={`/distill/runs/${repairs}`}>Open the distillation that it repairs</Link>
        </p>
      )}
      {run.sample && (
        <SampleDataNotice>
          The models are made up. The result is no more than a test of the path.
        </SampleDataNotice>
      )}
      {/* What the test found stands with both scores in its own part. */}
      {run.reason && !SAID_BY_THE_TEST.has(run.code ?? '') && (
        <Notice tone={tone} title={run.reason}>
          {run.next_step}
        </Notice>
      )}
      <Card title="Steps">
        <div>
          <JobStatusLabel state={run.state} />
        </div>
        <Steps run={run} />
      </Card>
      {several && (
        <Card title="Teachers">
          <TeachersOfRun teachers={run.teachers} />
        </Card>
      )}
      {run.step !== 'test' && <ReportPart run={run} onChanged={onChanged} />}
      {run.step !== 'test' &&
        (scores ? (
          <TrainingPart run={run} onChanged={onChanged} />
        ) : (
          <AnswersPart run={run} onChanged={onChanged} />
        ))}
      {repairs === null && <TestPart run={run} onChanged={onChanged} />}
      <Card title="What was estimated before the start">
        <EstimateView estimate={run.estimate} scores={scores} />
      </Card>
      <Dialog
        open={open === 'file'}
        title="Run file of this distillation"
        size="large"
        onClose={() => setOpen(null)}
      >
        <RunFile id={run.id} />
      </Dialog>
      <ConfirmDialog
        open={open === 'cancel'}
        title="Cancel this distillation?"
        confirmLabel="Cancel the distillation"
        cancelLabel="Keep it running"
        onClose={() => setOpen(null)}
        onConfirm={async () => {
          await unwrap(
            engine.POST('/api/v1/distill/runs/{run_id}/cancel', {
              params: { path: { run_id: run.id } },
            }),
          );
          onChanged();
        }}
      >
        It cannot go on later. Answers that were paid for are kept.
      </ConfirmDialog>
    </div>
  );
}

function Steps({ run }: { run: Run }) {
  const steps = stepsOf(run);
  const now = steps.findIndex((it) => it.id === run.step);
  return (
    <ol className="ds-steps">
      {steps.map((step, index) => {
        const done = index < now || run.state === 'succeeded';
        const current = index === now && !done;
        return (
          <li key={step.id} aria-current={current ? 'step' : undefined}>
            <span>
              {done ? (
                <StatusLabel tone="good">Done</StatusLabel>
              ) : current ? (
                <StatusLabel tone={ENDED.has(run.state) ? 'warn' : 'info'}>
                  {ENDED.has(run.state) ? 'Ended here' : 'Now'}
                </StatusLabel>
              ) : (
                <StatusLabel tone="quiet">Not yet</StatusLabel>
              )}
            </span>
            <div>
              <strong>{step.title}</strong>
              <div className="nx-hint">{step.about}</div>
            </div>
          </li>
        );
      })}
    </ol>
  );
}

function RunFile({ id }: { id: string }) {
  const file = useRequest(
    (signal) =>
      unwrap(
        engine.GET('/api/v1/distill/runs/{run_id}/file', {
          params: { path: { run_id: id } },
          parseAs: 'text',
          signal,
        }),
      ),
    [id],
  );
  return (
    <Load state={file} loadingLabel="Loading the run file">
      {(text) => <CodeView label="Run file" text={text} />}
    </Load>
  );
}
