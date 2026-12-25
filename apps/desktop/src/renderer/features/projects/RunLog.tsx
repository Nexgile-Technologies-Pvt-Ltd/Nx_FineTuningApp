/** What ran for a line, what started it, and how it ended (WS-5). */
import { type Schemas, unwrap } from '@nexgile/api-client';
import {
  Button,
  type Column,
  DataTable,
  EmptyState,
  formatDateTime,
  formatDuration,
  KeyValueList,
  Load,
  SelectField,
  SidePanel,
  TextField,
  Toolbar,
  useCursorRows,
  useRequest,
} from '@nexgile/ui';
import { useState } from 'react';
import { Link } from 'react-router';
import { engine } from '../../app/engine';
import { JobLink } from '../../app/JobTray';
import { useLiveReload } from '../../app/live';
import { type Outcome, OUTCOMES, StateLabel } from './stages';
import { type Line, type Stage, STAGES } from './words';

type Run = Schemas['LineRunView'];
type Entry = Schemas['RunEntryView'];
type Trigger = Schemas['TriggerKind'];

const TRIGGERS: Record<Trigger, string> = {
  user: 'Person',
  schedule: 'Schedule',
  document_change: 'Changed document',
  api: 'API',
};

const stageTitle = (stage: Stage) => STAGES.find((one) => one.id === stage)?.label ?? stage;

const seconds = (from: string, to: string) => (Date.parse(to) - Date.parse(from)) / 1000;

const columns: Array<Column<Run>> = [
  { id: 'started', header: 'Started', cell: (run) => formatDateTime(run.started_at), minWidth: 12 },
  {
    id: 'what',
    header: 'What',
    cell: (run) => <bdi>{run.summary}</bdi>,
    minWidth: 14,
    grow: 3,
  },
  { id: 'stage', header: 'Step', cell: (run) => stageTitle(run.stage), minWidth: 9 },
  {
    id: 'trigger',
    header: 'Started by',
    cell: (run) => (
      <>
        {TRIGGERS[run.trigger.kind]}: <bdi>{run.trigger.name}</bdi>
      </>
    ),
    minWidth: 12,
    grow: 2,
  },
  {
    id: 'took',
    header: 'Took',
    cell: (run) =>
      run.outcome === 'info' || !run.ended_at
        ? ''
        : formatDuration(seconds(run.started_at, run.ended_at)),
    align: 'end',
    minWidth: 6,
  },
  {
    id: 'outcome',
    header: 'Result',
    cell: (run) => <StateLabel look={OUTCOMES[run.outcome]} />,
    minWidth: 9,
  },
];

/** A day as the user sees it: from midnight to midnight on this computer. */
function midnight(day: string, plusDays = 0): string | undefined {
  const parts = /^(\d{4})-(\d{2})-(\d{2})$/.exec(day);
  if (!parts) return undefined;
  return new Date(
    Number(parts[1]),
    Number(parts[2]) - 1,
    Number(parts[3]) + plusDays,
  ).toISOString();
}

const NO_FILTER = { stage: 'all', outcome: 'all', trigger: 'all', from: '', to: '' } as const;
interface Filter {
  stage: Stage | 'all';
  outcome: Outcome | 'all';
  trigger: Trigger | 'all';
  from: string;
  to: string;
}

export function RunLog({ line }: { line: Line }) {
  const [filter, setFilter] = useState<Filter>(NO_FILTER);
  const [open, setOpen] = useState<Run | null>(null);
  const { stage, outcome, trigger, from, to } = filter;
  const rows = useCursorRows<Run>(
    async ({ cursor, limit, signal }) => {
      const since = midnight(from);
      const until = midnight(to, 1);
      const page = await unwrap(
        engine.GET('/api/v1/projects/lines/{line_id}/runs', {
          params: {
            path: { line_id: line.id },
            query: {
              limit,
              ...(cursor ? { cursor } : {}),
              ...(stage === 'all' ? {} : { stage }),
              ...(outcome === 'all' ? {} : { outcome: [outcome] }),
              ...(trigger === 'all' ? {} : { trigger }),
              ...(since ? { since } : {}),
              ...(until ? { until } : {}),
            },
          },
          signal,
        }),
      );
      return { items: page.items, nextCursor: page.next_cursor ?? null };
    },
    [line.id, stage, outcome, trigger, from, to],
    100,
  );
  useLiveReload(['projects.run_logged'], rows.reload);
  const isFiltered = Object.entries(NO_FILTER).some(
    ([name, value]) => filter[name as keyof Filter] !== value,
  );
  const set = (change: Partial<Filter>) => setFilter((old) => ({ ...old, ...change }));

  return (
    <div className="nx-stack">
      <Toolbar label="Filters">
        <SelectField<Filter['stage']>
          label="Step"
          value={stage}
          onChange={(next) => set({ stage: next })}
          options={[
            { value: 'all', label: 'All steps' },
            ...STAGES.map((one) => ({ value: one.id, label: one.label })),
          ]}
        />
        <SelectField<Filter['outcome']>
          label="Result"
          value={outcome}
          onChange={(next) => set({ outcome: next })}
          options={[
            { value: 'all', label: 'All results' },
            ...(Object.keys(OUTCOMES) as Outcome[]).map((value) => ({
              value,
              label: OUTCOMES[value].words,
            })),
          ]}
        />
        <SelectField<Filter['trigger']>
          label="Started by"
          value={trigger}
          onChange={(next) => set({ trigger: next })}
          options={[
            { value: 'all', label: 'Anything' },
            ...(Object.keys(TRIGGERS) as Trigger[]).map((value) => ({
              value,
              label: TRIGGERS[value],
            })),
          ]}
        />
        <TextField
          className="projects-day"
          label="From"
          type="date"
          value={from}
          onChange={(next) => set({ from: next })}
        />
        <TextField
          className="projects-day"
          label="To"
          type="date"
          value={to}
          onChange={(next) => set({ to: next })}
        />
      </Toolbar>
      <DataTable
        label="Run log"
        columns={columns}
        rows={rows}
        rowId={(run) => run.id}
        onOpenRow={setOpen}
        whenEmpty={
          isFiltered ? (
            <EmptyState
              title="Nothing matches these filters"
              action={<Button onClick={() => setFilter(NO_FILTER)}>Show everything</Button>}
            />
          ) : (
            <EmptyState title="Nothing has run yet">
              Every import, training run and test of this model line shows up here, with what
              started it.
            </EmptyState>
          )
        }
      />
      <SidePanel open={open !== null} title={open?.summary ?? ''} onClose={() => setOpen(null)}>
        {open && <RunDetails lineId={line.id} run={open} />}
      </SidePanel>
    </div>
  );
}

function RunDetails({ lineId, run }: { lineId: string; run: Run }) {
  const entries = useRequest(
    (signal) =>
      unwrap(
        engine.GET('/api/v1/projects/lines/{line_id}/runs/{run_id}/entries', {
          params: { path: { line_id: lineId, run_id: run.id } },
          signal,
        }),
      ),
    [lineId, run.id],
  );
  useLiveReload(['projects.run_logged'], entries.reload);
  return (
    <div className="nx-stack">
      <KeyValueList
        items={[
          { label: 'Step', value: stageTitle(run.stage) },
          {
            label: 'Started by',
            value: `${TRIGGERS[run.trigger.kind]}: ${run.trigger.name}`,
          },
        ]}
      />
      {(run.result_path || run.job_id) && (
        <p className="nx-row">
          {run.result_path && <Link to={run.result_path}>Open the result</Link>}
          {run.job_id && <JobLink id={run.job_id}>Show the job</JobLink>}
        </p>
      )}
      <Load state={entries} loadingLabel="Loading the run">
        {(all) => (
          <ol className="projects-entries" aria-label="What happened">
            {all.map((entry) => (
              <li key={entry.id}>
                <EntryView entry={entry} />
              </li>
            ))}
          </ol>
        )}
      </Load>
    </div>
  );
}

function EntryView({ entry }: { entry: Entry }) {
  if (entry.closed_from) {
    const since = entry.closed_from_is_known
      ? formatDateTime(entry.closed_from)
      : `some time after ${formatDateTime(entry.closed_from)}`;
    return (
      <>
        <p className="nx-hint">
          From {since} to {formatDateTime(entry.at)}
        </p>
        <p>{entry.summary}</p>
      </>
    );
  }
  return (
    <>
      <p className="nx-hint">{formatDateTime(entry.at, { seconds: true })}</p>
      <StateLabel look={OUTCOMES[entry.outcome]} />
      <p dir="auto">{entry.summary}</p>
      {entry.reason && <p dir="auto">{entry.reason}</p>}
    </>
  );
}
