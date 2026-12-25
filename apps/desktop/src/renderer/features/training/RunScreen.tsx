/** One run, live: losses, margin, GPU use, time left and what happened. */
import { type Schemas, unwrap } from '@nexgile/api-client';
import {
  Card,
  CodeView,
  type Column,
  DataTable,
  EmptyState,
  formatMemory,
  formatBytes,
  formatDateTime,
  formatDuration,
  formatNumber,
  JobStatusLabel,
  KeyValueList,
  Load,
  Notice,
  PageHeader,
  Progress,
  plural,
  SampleDataNotice,
  Tabs,
  useRequest,
} from '@nexgile/ui';
import { useEffect, useMemo, useState } from 'react';
import { Link } from 'react-router';
import { engine } from '../../app/engine';
import { ChartsOfVersion } from '../../app/evidence';
import type { ScreenProps } from '../../app/feature';
import {
  type Difference,
  ENDED,
  type Event,
  lastOf,
  type LiveEvents,
  placeOf,
  type Run,
  type StageValues,
  stagesOf,
  useRefresh,
  useRunEvents,
} from './data';
import { ModelDownload } from './ModelDownload';
import { RunActions } from './RunActions';
import { RunCharts } from './RunCharts';
import { SampleAnswers } from './reinforcement';
import './training.css';
import { fieldName, gpuUse, METHOD, PHASE, sentence, settingValue } from './words';

type TabId = 'events' | 'settings' | 'file' | 'result' | 'repeat';

export function RunScreen({ params }: ScreenProps) {
  const id = params.id ?? '';
  const run = useRequest(
    (signal) =>
      unwrap(
        engine.GET('/api/v1/training/runs/{run_id}', { params: { path: { run_id: id } }, signal }),
      ),
    [id],
  );
  const live = useRunEvents(id);
  const state = run.status === 'ready' ? run.data.state : null;
  // The events come with the state, so the page of the run is read again when that changes.
  const reload = run.status === 'ready' ? run.reload : null;
  useEffect(() => {
    if (live.state !== null && state !== null && live.state !== state) reload?.();
  }, [live.state, state, reload]);
  // A download, or a run that is sent to a GPU server, writes no events yet.
  const waits =
    run.status === 'ready' &&
    (run.data.loading !== null || Boolean(run.data.server_step) || !run.data.connected);
  useRefresh(waits, () => reload?.());

  return (
    <Load state={run} loadingLabel="Loading the run">
      {(data) => (
        <Details
          run={data}
          live={live}
          onChanged={() => {
            reload?.();
            live.follow();
          }}
        />
      )}
    </Load>
  );
}

function Details(props: { run: Run; live: LiveEvents; onChanged: () => void }) {
  const { run, live } = props;
  const [tab, setTab] = useState<TabId>('events');
  const stages = useMemo(() => stagesOf(live.events), [live.events]);
  // Reinforcement tuning keeps some answers of each step. New steps bring new ones.
  const graded = stages.reduce((sum, values) => sum + values.rewards.length, 0);
  return (
    <div className="nx-stack">
      <PageHeader
        title={run.name}
        trail={
          <>
            <Link to={`/training?${placeOf(run.project_id, run.line_id)}`}>Training</Link>
            {run.launch_id && (
              <>
                {' / '}
                <Link to={`/training/launches/${run.launch_id}`}>All candidates</Link>
              </>
            )}
          </>
        }
        actions={<RunActions run={run} onChanged={props.onChanged} />}
      >
        {run.custom ? (
          <>
            Trained by the custom script “{run.script_name}”. Learns from{' '}
            {run.dataset_names.join(', then ')}.
          </>
        ) : (
          <>
            {run.method_name}, weights in {run.weights_bits} bits. Learns from{' '}
            {run.dataset_names.join(', then ')}.
          </>
        )}
      </PageHeader>
      {run.sample && (
        <SampleDataNotice>
          This run used made-up rows or made-up values. Its numbers say nothing about quality.
        </SampleDataNotice>
      )}
      {run.parent_run_id && <Origin run={run} />}
      {run.search_id && (
        <p>
          A trial of{' '}
          <Link to={`/training/searches/${run.search_id}`}>a search for good settings</Link>. Pause,
          resume or end the search to change it.
        </p>
      )}
      {run.start_from_run_id && (
        <p>
          Goes on from the adapter of{' '}
          <Link to={`/training/runs/${run.start_from_run_id}`}>an earlier run</Link>.
        </p>
      )}
      <Reason run={run} />
      {live.problem && (
        <Notice
          tone="warn"
          title={
            live.readAt === null
              ? 'The values of this run cannot be read now'
              : `These are the values of ${formatDateTime(live.readAt, { seconds: true })}`
          }
        >
          {live.problem.detail} {live.problem.next_step}
        </Notice>
      )}
      <Now run={run} live={live} stages={stages} />
      {/* Once the run has become a version, its charts can go into the evidence pack (VIS-15). */}
      <ChartsOfVersion versionId={run.version_id}>
        <RunCharts run={run} events={live.events} stages={stages} />
      </ChartsOfVersion>
      {graded > 0 && <SampleAnswers runId={run.id} refreshKey={graded} />}
      <Tabs<TabId>
        label="Parts of this run"
        active={tab}
        onChange={setTab}
        tabs={[
          { id: 'events', label: 'Events' },
          { id: 'settings', label: 'Settings' },
          { id: 'file', label: 'Run file' },
          { id: 'result', label: 'Result' },
          ...(run.repeats_run_id ? [{ id: 'repeat' as const, label: 'Differences' }] : []),
        ]}
      >
        {tab === 'events' && <Events events={live.events} />}
        {tab === 'settings' && <RunSettings runId={run.id} />}
        {tab === 'file' && <RunFile runId={run.id} />}
        {tab === 'result' && <Result key={run.state} run={run} />}
        {tab === 'repeat' && <DifferencesTab run={run} />}
      </Tabs>
    </div>
  );
}

/** Where a fork comes from, and what is not as in its parent. */
function Origin({ run }: { run: Run }) {
  const changes = Object.entries(run.changes) as [string, [unknown, unknown]][];
  return (
    <Card title="Fork">
      <p>
        Goes on from step {formatNumber(run.parent_step)} of{' '}
        <Link to={`/training/runs/${run.parent_run_id}`}>an earlier run</Link>
        {changes.length === 0 ? ', with the same settings.' : ', with these changes:'}
      </p>
      {changes.length > 0 && (
        <KeyValueList
          items={changes.map(([field, [old, now]]) => ({
            label: fieldName(field),
            value: `from ${settingValue(field, old)} to ${settingValue(field, now)}`,
          }))}
        />
      )}
    </Card>
  );
}

function Reason({ run }: { run: Run }) {
  if (run.state === 'succeeded' || !run.reason) return null;
  const tone = run.state === 'failed' ? 'bad' : run.code === 'downloading' ? 'info' : 'warn';
  return (
    <Notice tone={tone} title={run.reason}>
      {run.next_step}
    </Notice>
  );
}

const four = (value: number | null | undefined) =>
  formatNumber(value, { maximumFractionDigits: 4 });

function Now(props: { run: Run; live: LiveEvents; stages: readonly StageValues[] }) {
  const { run, live, stages } = props;
  const now = stages.at(-1);
  const step = now?.steps.at(-1) ?? null;
  const check = now?.checks.at(-1) ?? null;
  const phase = lastOf(live.events, 'phase');
  const memory = lastOf(live.events, 'memory');
  const ended = ENDED.has(run.state);
  const total = step?.total_steps ?? now?.rows?.total_steps ?? null;
  const part = stages.length > 1 ? `Part ${stages.length}: ` : '';
  const cut = now?.rows;
  return (
    <Card title={ended ? 'How it ended' : 'Now'}>
      <div>
        <JobStatusLabel state={run.state} />
      </div>
      {run.loading && <ModelDownload loading={run.loading} />}
      {run.connected ? (
        run.server_step && <p role="status">{run.server_step}</p>
      ) : (
        <Notice tone="warn" title="The line to the GPU server is down">
          The run goes on there, and the app tries again. {run.server_step}
        </Notice>
      )}
      {run.state === 'queued' && run.expected_start && (
        <p role="status">It may begin at {formatDateTime(run.expected_start)}.</p>
      )}
      {run.interruptions > 0 && (
        <p>
          Another run of its business unit took its GPU {plural(run.interruptions, 'time', 'times')}
          . It went on from its last checkpoint each time.
        </p>
      )}
      {run.state === 'running' && (
        <Progress
          label={`${part}${phase ? PHASE[phase.phase] : 'Starting'}`}
          value={step && total ? step.step / total : null}
          {...(total !== null && {
            detail: `Step ${formatNumber(step?.step ?? 0)} of ${formatNumber(total)}`,
          })}
        />
      )}
      <KeyValueList
        items={[
          { label: 'Training loss', value: step ? four(step.loss) : 'no data' },
          {
            label: 'Validation loss',
            value: check ? four(check.loss) : 'no data',
          },
          {
            label: 'Best checkpoint',
            value: now?.best
              ? `Step ${formatNumber(now.best.step)}, with a loss of ${four(now.best.loss)}`
              : 'no data',
          },
          ...(step?.margin == null
            ? []
            : [{ label: 'Preference margin', value: four(step.margin) }]),
          { label: 'GPU use', value: step ? gpuUse(step.gpus) : 'no data' },
          {
            label: 'Memory at the highest point',
            value: memory
              ? memory.limit_bytes == null
                ? formatMemory(memory.total_bytes)
                : `${formatMemory(memory.total_bytes)} of ${formatMemory(memory.limit_bytes)}`
              : 'no data',
          },
          { label: 'Tokens per second', value: formatNumber(step?.tokens_per_second) },
          {
            label: 'Working time',
            value: formatDuration(live.events.at(-1)?.elapsed_s),
          },
          ...(ended
            ? []
            : [
                {
                  label: 'Time left',
                  value:
                    step?.time_left_s == null ? 'not known yet' : formatDuration(step.time_left_s),
                },
              ]),
          {
            label: 'Rows cut because they are too long',
            value: cut
              ? `${formatNumber(cut.cut_rows)} of ${formatNumber(cut.train_rows + cut.validation_rows)}`
              : 'no data',
          },
          { label: 'Rows left out', value: cut ? formatNumber(cut.dropped_rows) : 'no data' },
        ]}
      />
    </Card>
  );
}

/** Steps and memory are in the charts. Here they would hide the few events that matter. */
const QUIET: ReadonlySet<Event['type']> = new Set(['step', 'memory']);

function Events({ events }: { events: readonly Event[] }) {
  const end = lastOf(events, 'end');
  const shown = events
    .filter((event) => !QUIET.has(event.type))
    // The end of the last part is the end of the run, with the same words.
    .filter((event) => event.type !== 'stage_end' || event.message !== end?.message)
    .reverse();
  if (shown.length === 0)
    return (
      <EmptyState title="Nothing has happened yet">
        The events appear here as soon as the run starts.
      </EmptyState>
    );
  return (
    <>
      <p className="nx-hint">The newest first. The steps are in the charts.</p>
      <ul className="tr-events" aria-label="Events">
        {shown.map((event) => (
          <li key={event.seq}>
            <time dateTime={event.at}>{formatDuration(event.elapsed_s)}</time>
            <span>
              {event.type === 'warning' && <strong>Warning: </strong>}
              {sentence(event)}
            </span>
          </li>
        ))}
      </ul>
    </>
  );
}

/** `{adapter: {rank: 16}}` as `adapter.rank` and 16. Lists of parts get their number. */
function settingsIn(value: unknown, field = ''): [string, unknown][] {
  if (Array.isArray(value) && value.some((it) => typeof it === 'object'))
    return value.flatMap((it, number) => settingsIn(it, `${field}[${number}]`));
  if (value === null || typeof value !== 'object' || Array.isArray(value)) return [[field, value]];
  return Object.entries(value).flatMap(([name, it]) =>
    settingsIn(it, field ? `${field}.${name}` : name),
  );
}

function RunSettings({ runId }: { runId: string }) {
  const settings = useRequest(
    (signal) =>
      unwrap(
        engine.GET('/api/v1/training/runs/{run_id}/settings', {
          params: { path: { run_id: runId } },
          signal,
        }),
      ),
    [runId],
  );
  return (
    <Load state={settings} loadingLabel="Loading the settings">
      {({ adapter, precision, parts, validation, checkpoints, seed }) => (
        <div className="nx-stack">
          <p className="nx-hint">
            As they were when this run started. The app may recommend other ones today.
          </p>
          {parts.map((part, number) => (
            <SettingsPart
              key={part.method}
              title={
                (METHOD[part.method] ?? part.method) +
                (parts.length > 1 ? `, part ${number + 1}` : '')
              }
              values={part.settings}
            />
          ))}
          <SettingsPart title="Adapter" values={{ ...adapter, ...precision, seed }} />
          <SettingsPart title="Validation" values={validation} />
          <SettingsPart title="Checkpoints" values={checkpoints} />
        </div>
      )}
    </Load>
  );
}

function SettingsPart({ title, values }: { title: string; values: object | undefined }) {
  return (
    <section aria-label={title}>
      <h3>{title}</h3>
      <KeyValueList
        items={settingsIn(values ?? {})
          .filter(([, value]) => value !== null)
          .map(([field, value]) => ({
            label: fieldName(field),
            value: settingValue(field, value),
          }))}
      />
    </section>
  );
}

function RunFile({ runId }: { runId: string }) {
  const file = useRequest(
    (signal) =>
      unwrap(
        engine.GET('/api/v1/training/runs/{run_id}/file', {
          params: { path: { run_id: runId } },
          parseAs: 'text',
          signal,
        }),
      ),
    [runId],
  );
  return (
    <Load state={file} loadingLabel="Loading the run file">
      {(text) => (
        <>
          <p className="nx-hint">
            All choices of this run. Start a run from this text, and it does the same again.
          </p>
          <CodeView label="Run file" text={text} />
        </>
      )}
    </Load>
  );
}

const fileColumns: ReadonlyArray<Column<Schemas['ResultFile']>> = [
  { id: 'name', header: 'File', cell: (it) => it.name, minWidth: 12 },
  { id: 'size', header: 'Size', cell: (it) => formatBytes(it.size_bytes), align: 'end' },
  {
    id: 'digest',
    header: 'Digest',
    cell: (it) => <code className="tr-digest">{it.digest}</code>,
    minWidth: 16,
    grow: 3,
  },
];

function Result({ run }: { run: Run }) {
  const path = { params: { path: { run_id: run.id } } };
  const found = useRequest(
    async (signal) => ({
      files: await unwrap(engine.GET('/api/v1/training/runs/{run_id}/files', { ...path, signal })),
      record: await unwrap(
        engine.GET('/api/v1/training/runs/{run_id}/record', { ...path, signal }),
      ),
    }),
    [run.id],
  );
  return (
    <Load
      state={found}
      loadingLabel="Loading the result"
      isEmpty={(data) => data.files.length === 0 && data.record === null}
      whenEmpty={
        <EmptyState title="There is no result yet">
          The adapter and the record of the run appear here when it has ended.
        </EmptyState>
      }
    >
      {({ files, record }) => (
        <div className="nx-stack">
          {files.length > 0 ? (
            <DataTable
              label="Files of the result"
              columns={fileColumns}
              rows={files}
              rowId={(it) => it.name}
              layout="fit"
            />
          ) : (
            <Notice tone="info">This run left no adapter that can be used.</Notice>
          )}
          {record?.adapter?.format === 'mlx' && (
            <Notice tone="info" title="This adapter is in the format of MLX">
              The chat on a Mac with the same base model uses it as it is. Other model servers get a
              copy that the app converts by itself. A DoRA adapter from a Mac cannot be converted
              yet.
            </Notice>
          )}
          {record && <Record record={record} />}
        </div>
      )}
    </Load>
  );
}

function Record({ record }: { record: Omit<Schemas['RunRecord'], 'parent'> }) {
  const { environment } = record;
  return (
    <Card title="Record">
      <KeyValueList
        items={[
          { label: 'Seed', value: String(record.seed) },
          { label: 'Base model', value: `${record.base_model.id}, ${record.base_model.commit}` },
          {
            label: 'Datasets',
            value: record.datasets.map((it) => it.digest).join(', '),
          },
          { label: 'Run file', value: <code className="tr-digest">{record.run_file_digest}</code> },
          {
            label: 'Device',
            value: environment.devices.map((device) => device.name).join(', '),
          },
          { label: 'System', value: `${environment.system}, Python ${environment.python}` },
          { label: 'Version of the app', value: environment.code_version },
          {
            label: 'Packages',
            value: Object.entries(environment.packages)
              .map(([name, version]) => `${name} ${version}`)
              .join(', '),
          },
          { label: 'Working time', value: formatDuration(record.working_seconds) },
          { label: 'GPU hours', value: formatNumber(record.gpu_hours) },
          { label: 'Tokens', value: formatNumber(record.tokens) },
          {
            label: 'Training compute',
            value: record.compute_estimate
              ? `about ${record.compute_estimate.flops.toExponential(1)} FLOP (${record.compute_estimate.method})`
              : 'no data',
          },
        ]}
      />
    </Card>
  );
}

const differenceColumns: ReadonlyArray<Column<Difference>> = [
  { id: 'name', header: 'What', cell: (it) => it.name },
  { id: 'then', header: 'Before', cell: (it) => it.then },
  { id: 'now', header: 'In this run', cell: (it) => it.now },
];

function DifferencesTab({ run }: { run: Run }) {
  const found = useRequest(
    (signal) =>
      unwrap(
        engine.GET('/api/v1/training/runs/{run_id}/differences', {
          params: { path: { run_id: run.id } },
          signal,
        }),
      ),
    [run.id, run.state],
  );
  const waiting = found.status === 'ready' && !found.data.known && !ENDED.has(run.state);
  useRefresh(waiting, () => found.status === 'ready' && found.reload());
  return (
    <Load state={found} loadingLabel="Comparing the two runs">
      {(data) => (
        <div className="nx-stack">
          <p>
            This run uses the same run file as{' '}
            <Link to={`/training/runs/${run.repeats_run_id}`}>an earlier run</Link>.
          </p>
          {!data.known ? (
            <Notice tone="info">
              The software and the hardware can be compared as soon as both runs have started.
            </Notice>
          ) : data.differences.length === 0 ? (
            <Notice tone="good">The software and the hardware are the same.</Notice>
          ) : (
            <>
              <Notice tone="warn" title="The result can differ a little">
                Not everything is as it was.
              </Notice>
              <DataTable
                label="Differences"
                columns={differenceColumns}
                rows={data.differences}
                rowId={(it) => it.name}
                layout="fit"
              />
            </>
          )}
        </div>
      )}
    </Load>
  );
}
