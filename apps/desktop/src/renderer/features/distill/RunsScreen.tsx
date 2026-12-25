/** The distillations of a model line. */
import { unwrap } from '@nexgile/api-client';
import {
  Button,
  type Column,
  DataTable,
  EmptyState,
  formatDateTime,
  formatNumber,
  JobStatusLabel,
  Load,
  PageHeader,
  useRequest,
} from '@nexgile/ui';
import { useNavigate } from 'react-router';
import { engine } from '../../app/engine';
import type { ScreenProps } from '../../app/feature';
import { useLiveReload } from '../../app/live';
import { placeOf, type Run } from './data';
import { WithLine } from './WithLine';
import { stepsOf } from './words';
import './distill.css';

const stepTitle = (run: Run) => stepsOf(run).find((it) => it.id === run.step)?.title ?? run.step;

const columns: ReadonlyArray<Column<Run>> = [
  { id: 'student', header: 'Student', cell: (run) => run.student_name, minWidth: 10, grow: 2 },
  {
    id: 'teacher',
    header: 'Teacher',
    cell: (run) => (
      <>
        {run.teacher_name}
        {run.method === 'on_policy' && <div className="nx-hint">Scores the student’s answers</div>}
        {run.repairs_run_id !== null && <div className="nx-hint">Wins back general skills</div>}
      </>
    ),
    minWidth: 10,
    grow: 2,
  },
  {
    id: 'state',
    header: 'State',
    cell: (run) => (
      <>
        <JobStatusLabel state={run.state} />
        {(run.headline ?? run.reason) && (
          <div className="nx-hint">{run.headline ?? run.reason}</div>
        )}
      </>
    ),
    minWidth: 9,
    grow: 2,
  },
  { id: 'step', header: 'Step', cell: stepTitle, minWidth: 9 },
  {
    id: 'prompts',
    header: 'Prompts',
    cell: (run) => formatNumber(run.prompts),
    align: 'end',
    minWidth: 6,
  },
  {
    id: 'started',
    header: 'Started',
    cell: (run) => formatDateTime(run.created_at),
    minWidth: 9,
  },
];

export function RunsScreen(props: ScreenProps) {
  return (
    <WithLine path="/distill" screen={props}>
      {(projectId, lineId) => <RunsOfLine key={lineId} projectId={projectId} lineId={lineId} />}
    </WithLine>
  );
}

function RunsOfLine({ projectId, lineId }: { projectId: string; lineId: string }) {
  const navigate = useNavigate();
  const runs = useRequest(
    (signal) =>
      unwrap(
        engine.GET('/api/v1/distill/runs', { params: { query: { line_id: lineId } }, signal }),
      ),
    [lineId],
  );
  useLiveReload(['distill.run'], runs.reload);
  const create = (
    <Button
      variant="primary"
      icon="add"
      onClick={() => void navigate(`/distill/new?${placeOf(projectId, lineId)}`)}
    >
      Start a distillation
    </Button>
  );
  const any = runs.status === 'ready' && runs.data.length > 0;
  return (
    <div className="nx-stack">
      <PageHeader title="Distillation" actions={any ? create : undefined}>
        A small model learns from the answers of a larger one. You need questions, and no answers.
      </PageHeader>
      <Load
        state={runs}
        loadingLabel="Loading distillations"
        isEmpty={(data) => data.length === 0}
        whenEmpty={
          <EmptyState title="No distillations yet" action={create}>
            Use one when a large model solves the task, and you want a small one that costs less.
          </EmptyState>
        }
      >
        {(data) => (
          <DataTable
            label="Distillations"
            layout="fit"
            columns={columns}
            rows={data}
            rowId={(run) => run.id}
            onOpenRow={(run) => void navigate(`/distill/runs/${run.id}`)}
          />
        )}
      </Load>
    </div>
  );
}
