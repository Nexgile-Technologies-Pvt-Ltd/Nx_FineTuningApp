/** The candidates of one launch side by side: live while they run, a comparison when they ended. */
import { type Schemas, unwrap } from '@nexgile/api-client';
import {
  Card,
  type Column,
  DataTable,
  EmptyState,
  formatDateTime,
  formatDuration,
  formatNumber,
  JobStatusLabel,
  KeyValueList,
  Load,
  Notice,
  PageHeader,
  plural,
  Progress,
  SampleDataNotice,
  useRequest,
} from '@nexgile/ui';
import { Link, useNavigate } from 'react-router';
import { engine } from '../../app/engine';
import type { ScreenProps } from '../../app/feature';
import {
  type CandidateResult,
  ENDED,
  type LaunchDetail,
  placeOf,
  type Run,
  useRefresh,
} from './data';
import { LaunchCharts } from './LaunchCharts';
import { ModelDownload } from './ModelDownload';
import './training.css';
import { gpuUse, PHASE } from './words';

interface Candidate {
  run: Run;
  result: CandidateResult | undefined;
}

const four = (value: number | null | undefined) =>
  formatNumber(value, { maximumFractionDigits: 4 });

export function LaunchPage({ params }: ScreenProps) {
  const id = params.id ?? '';
  const launch = useRequest(
    (signal) =>
      unwrap(
        engine.GET('/api/v1/training/launches/{launch_id}', {
          params: { path: { launch_id: id } },
          signal,
        }),
      ),
    [id],
  );
  const active = launch.status === 'ready' && launch.data.runs.some((run) => !ENDED.has(run.state));
  useRefresh(active, () => launch.status === 'ready' && launch.reload());
  return (
    <Load state={launch} loadingLabel="Loading the candidates">
      {(data) => <Details launch={data} />}
    </Load>
  );
}

function Details({ launch }: { launch: LaunchDetail }) {
  const results = new Map(launch.results.map((result) => [result.run_id, result]));
  const candidates = launch.runs.map((run) => ({ run, result: results.get(run.id) }));
  const open = candidates.filter(({ run }) => !ENDED.has(run.state));
  const waiting = open.filter(({ run }) => run.state === 'queued' && !run.loading);
  return (
    <div className="nx-stack">
      <PageHeader
        title={launch.name}
        trail={<Link to={`/training?${placeOf(launch.project_id, launch.line_id)}`}>Training</Link>}
      >
        {open.length === 0
          ? `${plural(candidates.length, 'candidate has', 'candidates have')} ended.`
          : `${open.length} of ${plural(candidates.length, 'candidate', 'candidates')} still to finish.`}{' '}
        Started {formatDateTime(launch.created_at)}.
      </PageHeader>
      {candidates.some(({ run }) => run.sample) && (
        <SampleDataNotice>
          These runs used made-up rows or made-up values. Their numbers say nothing about quality.
        </SampleDataNotice>
      )}
      {launch.common_cause && (
        <Notice tone="bad" title={launch.common_cause.detail}>
          {launch.common_cause.next_step}
        </Notice>
      )}
      {open.length > 0 && (
        <ul className="tr-candidates">
          {candidates.map((candidate) => (
            <li key={candidate.run.id}>
              <Live
                candidate={candidate}
                place={waiting.findIndex(({ run }) => run.id === candidate.run.id) + 1}
              />
            </li>
          ))}
        </ul>
      )}
      {open.length === 0 && <Comparison candidates={candidates} />}
      <LaunchCharts runs={launch.runs} />
      {launch.left_out.length > 0 && <LeftOut items={launch.left_out} />}
    </div>
  );
}

function Live({ candidate, place }: { candidate: Candidate; place: number }) {
  const { run, result } = candidate;
  const known = result && result.total_steps !== null;
  return (
    <Card
      title={run.model_name}
      actions={<Link to={`/training/runs/${run.id}`}>Open {run.model_name}</Link>}
    >
      <div>
        <JobStatusLabel state={run.state} />
      </div>
      {run.loading ? (
        <ModelDownload loading={run.loading} />
      ) : (
        run.state === 'queued' && <p>Waiting for the GPU, number {place} in the queue.</p>
      )}
      {run.state !== 'running' && run.reason && <p>{run.reason}</p>}
      {run.state === 'running' && (
        <Progress
          label={result?.phase ? PHASE[result.phase] : 'Starting'}
          value={known ? result.steps / (result.total_steps ?? 1) : null}
          {...(known && {
            detail: `Step ${formatNumber(result.steps)} of ${formatNumber(result.total_steps)}`,
          })}
        />
      )}
      <KeyValueList
        items={[
          { label: 'Training loss', value: four(result?.train_loss) },
          { label: 'Lowest validation loss', value: four(result?.validation_loss) },
          ...(result?.margin == null
            ? []
            : [{ label: 'Preference margin', value: four(result.margin) }]),
          {
            label: 'GPU use',
            value: result && result.steps > 0 ? gpuUse(result.gpus) : 'no data',
          },
          {
            label: 'Time left',
            value: ENDED.has(run.state)
              ? 'none'
              : result?.time_left_seconds == null
                ? 'not known yet'
                : formatDuration(result.time_left_seconds),
          },
        ]}
      />
    </Card>
  );
}

const columns: ReadonlyArray<Column<Candidate>> = [
  { id: 'model', header: 'Candidate', cell: ({ run }) => run.model_name, minWidth: 11, grow: 2 },
  {
    id: 'state',
    header: 'State',
    cell: ({ run }) => (
      <>
        <JobStatusLabel state={run.state} />
        {run.state !== 'succeeded' && run.reason && <div className="nx-hint">{run.reason}</div>}
      </>
    ),
    minWidth: 9,
    grow: 2,
  },
  {
    id: 'method',
    header: 'Method',
    cell: ({ run }) => `${run.method_name}, ${run.weights_bits} bits`,
    minWidth: 7,
  },
  {
    id: 'validation',
    header: 'Lowest validation loss',
    cell: ({ result }) => four(result?.validation_loss),
    align: 'end',
    minWidth: 7,
  },
  {
    id: 'best',
    header: 'Best step',
    cell: ({ result }) =>
      result?.best_step == null
        ? 'no data'
        : `${formatNumber(result.best_step)} of ${formatNumber(result.total_steps)}`,
    align: 'end',
    minWidth: 6,
  },
  {
    id: 'margin',
    header: 'Margin',
    cell: ({ result }) => four(result?.margin),
    align: 'end',
    minWidth: 5,
  },
  {
    id: 'cut',
    header: 'Rows cut',
    cell: ({ result }) =>
      result?.cut_rows == null
        ? 'no data'
        : `${formatNumber(result.cut_rows)} of ${formatNumber(result.train_rows)}`,
    align: 'end',
    minWidth: 6,
  },
  {
    id: 'time',
    header: 'Working time',
    cell: ({ result }) =>
      result?.working_seconds == null ? 'no data' : formatDuration(result.working_seconds),
    align: 'end',
    minWidth: 6,
  },
  {
    id: 'gpu',
    header: 'GPU hours',
    cell: ({ result }) => formatNumber(result?.gpu_hours),
    align: 'end',
    minWidth: 5,
  },
];

function Comparison({ candidates }: { candidates: readonly Candidate[] }) {
  const navigate = useNavigate();
  const done = candidates.filter(({ run }) => run.state === 'succeeded').length;
  return (
    <Card title="Comparison">
      {done > 1 && (
        <Notice tone="info" title="A lower loss does not make one of them the better model">
          Each model cuts text into tokens in its own way, so their losses cannot be compared with
          each other. Test them with the same test set to choose one.
        </Notice>
      )}
      <DataTable
        label="Candidates"
        columns={
          candidates.some(({ result }) => result?.margin != null)
            ? columns
            : columns.filter((column) => column.id !== 'margin')
        }
        rows={candidates}
        rowId={({ run }) => run.id}
        onOpenRow={({ run }) => void navigate(`/training/runs/${run.id}`)}
        layout="fit"
        whenEmpty={<EmptyState title="Nothing was started" />}
      />
    </Card>
  );
}

function LeftOut({ items }: { items: ReadonlyArray<Schemas['LaunchLeftOut']> }) {
  return (
    <Card title="Not started">
      <KeyValueList items={items.map((it) => ({ label: it.model_name, value: it.reason }))} />
    </Card>
  );
}
