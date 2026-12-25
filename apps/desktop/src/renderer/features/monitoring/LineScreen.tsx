/** One model line: its next check, its results over time, and every check (MON-1). */
import { unwrap } from '@nexgile/api-client';
import {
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
  PageHeader,
  type Problem,
  SelectField,
  toProblem,
  useRequest,
} from '@nexgile/ui';
import { Chart } from '@nexgile/ui/charts';
import { useEffect, useState } from 'react';
import { Link, useNavigate } from 'react-router';
import { engine } from '../../app/engine';
import type { ScreenProps } from '../../app/feature';
import { useLiveReload } from '../../app/live';
import { AlertCards, ClosedAlerts } from './AlertCards';
import { ScheduleDialog } from './ScheduleDialog';
import { OpenStepBack, StepBackCard, type StepBackWatch } from './StepBack';
import { comparable, trendChart } from './trendChart';
import {
  type Alert,
  CheckLabel,
  type LiveCheck,
  points,
  resultWords,
  scheduleWords,
  TOPICS,
  type Watch,
  WatchLabel,
  watchTone,
} from './words';

const SHOWN = 100;
/** The app counts the live requests twice a minute, and tells nobody when nothing is wrong. */
const LOOK_EVERY_MS = 30_000;

export function LineScreen({ params }: ScreenProps) {
  const id = params.id ?? '';
  const path = { line_id: id };
  const state = useRequest(
    async (signal) => {
      const [watch, checks, alerts, stepBack, cases] = await Promise.all([
        unwrap(engine.GET('/api/v1/monitoring/lines/{line_id}', { params: { path }, signal })),
        unwrap(
          engine.GET('/api/v1/monitoring/lines/{line_id}/checks', {
            params: { path, query: { limit: SHOWN } },
            signal,
          }),
        ),
        unwrap(
          engine.GET('/api/v1/monitoring/alerts', {
            params: { query: { line_id: id, only_open: false } },
            signal,
          }),
        ),
        unwrap(
          engine.GET('/api/v1/monitoring/lines/{line_id}/step-back', { params: { path }, signal }),
        ),
        unwrap(
          engine.GET('/api/v1/monitoring/lines/{line_id}/test-cases/watch', {
            params: { path },
            signal,
          }),
        ),
      ]);
      return { watch, checks, alerts, stepBack, waiting: cases.to_decide + cases.blind_cases };
    },
    [id],
  );
  const { reload } = state;
  useLiveReload(TOPICS, reload);
  useEffect(() => {
    const timer = setInterval(reload, LOOK_EVERY_MS);
    return () => clearInterval(timer);
  }, [reload]);
  return (
    <Load state={state} loadingLabel="Loading the checks">
      {(loaded) => <Line {...loaded} reload={reload} />}
    </Load>
  );
}

interface LineProps {
  watch: Watch;
  checks: readonly LiveCheck[];
  alerts: readonly Alert[];
  stepBack: StepBackWatch;
  /** Test cases that rest on a document that changed. */
  waiting: number;
  reload: () => void;
}

function Line({ watch, checks, alerts, stepBack, waiting, reload }: LineProps) {
  const [editing, setEditing] = useState(false);
  const [busy, setBusy] = useState(false);
  const [problem, setProblem] = useState<Problem>();
  const isLive = watch.live_versions.length > 0;
  const open = alerts.filter((it) => it.is_open);

  async function checkNow() {
    setBusy(true);
    setProblem(undefined);
    try {
      await unwrap(
        engine.POST('/api/v1/monitoring/lines/{line_id}/checks', {
          params: { path: { line_id: watch.line_id } },
        }),
      );
      reload();
    } catch (error) {
      setProblem(toProblem(error));
    } finally {
      setBusy(false);
    }
  }

  function blocked(): string | null {
    if (!isLive) return 'No version answers real users, so there is nothing to check.';
    if (!watch.running) return null;
    return watch.running.state === 'running'
      ? `A check of ${watch.running.version_name} runs now.`
      : `A check of ${watch.running.version_name} waits until another one is done.`;
  }

  return (
    <div className="nx-stack">
      <PageHeader
        title={`Checks of ${watch.line_name}`}
        trail={<Link to="/monitoring">Live checks</Link>}
        actions={
          <>
            <Link to={`/monitoring/lines/${watch.line_id}/traffic`}>Live traffic</Link>
            <Link to={`/monitoring/lines/${watch.line_id}/refresh`}>Refresh</Link>
            <Link to={`/monitoring/lines/${watch.line_id}/test-cases`}>
              Test cases{waiting > 0 && ` (${formatNumber(waiting)} to decide)`}
            </Link>
            <Button onClick={() => setEditing(true)}>Change the schedule</Button>
            <Button busy={busy} blockedReason={blocked()} onClick={checkNow}>
              Check now
            </Button>
          </>
        }
      >
        <WatchLabel state={watch.state} />
      </PageHeader>
      {problem && <ErrorState problem={problem} compact />}
      <OpenStepBack watch={stepBack} onChanged={reload} />
      <AlertCards alerts={open.filter((it) => it.kind !== 'stepped_back')} onClosed={reload} />
      {watch.state !== 'fine' && watch.alerts.length === 0 && (
        <Notice tone={watchTone(watch.state)}>{watch.reason}</Notice>
      )}
      <StepBackCard watch={stepBack} onChanged={reload} />
      <Card title="Schedule">
        <KeyValueList items={facts(watch)} />
      </Card>
      <Trend watch={watch} checks={checks} />
      <Card title="Checks">
        <Checks checks={checks} />
      </Card>
      <ClosedAlerts alerts={alerts} />
      {editing && (
        <ScheduleDialog
          watch={watch}
          onClose={() => setEditing(false)}
          onSaved={() => {
            setEditing(false);
            reload();
          }}
        />
      )}
    </div>
  );
}

function facts(watch: Watch) {
  const { schedule, last, running } = watch;
  let next = 'None';
  if (watch.next_check_at) next = formatDateTime(watch.next_check_at);
  else if (watch.state === 'no_live_version') next = 'As soon as a version is live';
  return [
    {
      label: 'Next check',
      value: running ? (
        <>
          <CheckLabel check={running} /> The one after that: {next}
        </>
      ) : (
        next
      ),
    },
    { label: 'How often', value: scheduleWords(schedule) },
    { label: 'Longest time', value: `${formatNumber(schedule.time_limit_minutes)} minutes` },
    { label: 'Live now', value: watch.live_versions.join(', ') || 'No version' },
    {
      label: 'Last check',
      value: last ? (
        <>
          <CheckLabel check={last} />{' '}
          <Link to={`/monitoring/checks/${last.id}`}>{formatDateTime(last.ended_at)}</Link>
        </>
      ) : (
        'Never'
      ),
    },
  ];
}

const ALL = 'all';

function Trend({ watch, checks }: { watch: Watch; checks: readonly LiveCheck[] }) {
  const [part, setPart] = useState(ALL);
  const shown = comparable(checks);
  if (shown.length === 0) return null;
  const names = new Set(shown.flatMap((it) => it.parts?.flatMap((p) => p.name ?? []) ?? []));
  const chosen = names.has(part) ? part : null;
  return (
    <Card title="Results over time">
      {names.size > 0 && (
        <SelectField
          label="Part of the test set"
          value={chosen ?? ALL}
          onChange={setPart}
          options={[
            { value: ALL, label: 'All cases' },
            ...[...names].map((name) => ({ value: name, label: name })),
          ]}
        />
      )}
      <Chart
        chart={trendChart}
        data={{
          lineName: watch.line_name,
          checks: shown,
          part: chosen,
          madeUp: watch.line_name.startsWith('Sample:'),
        }}
      />
    </Card>
  );
}

const columns: ReadonlyArray<Column<LiveCheck>> = [
  {
    id: 'when',
    header: 'When',
    cell: (row) => formatDateTime(row.started_at ?? row.due_at),
    minWidth: 11,
  },
  { id: 'version', header: 'Version', cell: (row) => row.version_name, minWidth: 5 },
  { id: 'state', header: 'Outcome', cell: (row) => <CheckLabel check={row} />, minWidth: 10 },
  { id: 'result', header: 'Right answers', cell: result, minWidth: 12 },
  { id: 'change', header: 'Since the start', cell: change, minWidth: 8 },
  {
    id: 'note',
    header: 'Why',
    cell: (row) => row.reason ?? row.findings?.map((it) => it.title).join('. ') ?? '',
    grow: 2,
    minWidth: 12,
  },
];

function result(row: LiveCheck) {
  const whole = row.parts?.[0];
  return whole ? resultWords(whole) : '';
}

function change(row: LiveCheck) {
  const whole = row.parts?.[0];
  if (row.is_start) return 'The start';
  return whole?.change == null ? '' : points(whole.change);
}

function Checks({ checks }: { checks: readonly LiveCheck[] }) {
  const navigate = useNavigate();
  return (
    <>
      <DataTable
        label="Checks"
        columns={columns}
        rows={checks}
        rowId={(row) => row.id}
        onOpenRow={(row) => navigate(`/monitoring/checks/${row.id}`)}
        whenEmpty={
          <EmptyState title="No check yet">
            The first one runs at the next time of the schedule. You can also start one now.
          </EmptyState>
        }
      />
      {checks.length === SHOWN && <p>These are the newest {SHOWN} checks.</p>}
    </>
  );
}
