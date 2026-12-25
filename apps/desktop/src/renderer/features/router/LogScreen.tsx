/** The decision log: why each request went to its model (RTR-9). It never shows a text. */
import { type Schemas, unwrap } from '@nexgile/api-client';
import {
  Button,
  Card,
  type Column,
  DataTable,
  EmptyState,
  ErrorState,
  formatDateTime,
  formatMoney,
  formatNumber,
  Load,
  MenuButton,
  NO_VALUE,
  Notice,
  type Problem,
  SearchField,
  SelectField,
  StatusLabel,
  toProblem,
  Toolbar,
  useCursorRows,
  useRequest,
} from '@nexgile/ui';
import { type FormEvent, useMemo, useState } from 'react';
import { engine } from '../../app/engine';
import type { ScreenProps } from '../../app/feature';
import { LogEntryPanel } from './LogEntryPanel';
import { LogNotices, LogTimeCard, useLogState } from './LogStateCard';
import {
  type LogEntry,
  type Outcome,
  OUTCOMES,
  PERIODS,
  type Period,
  startOf,
  taskWords,
  timeWords,
} from './log';
import { projectOf, RouterFrame } from './RouterFrame';
import { saveFile } from './save';

const UNKNOWN_TASK = '?unknown';

const COLUMNS: ReadonlyArray<Column<LogEntry>> = [
  {
    id: 'at',
    header: 'Time',
    minWidth: 14,
    cell: (row) => formatDateTime(row.at, { seconds: true }),
  },
  { id: 'agent', header: 'Agent', minWidth: 10, grow: 2, cell: (row) => row.agent_name },
  { id: 'task', header: 'Task', minWidth: 9, cell: taskWords },
  {
    id: 'model',
    header: 'Model',
    minWidth: 11,
    grow: 2,
    cell: (row) => row.target_name ?? 'None',
  },
  {
    id: 'result',
    header: 'Result',
    minWidth: 10,
    cell: (row) => (
      <StatusLabel tone={OUTCOMES[row.result].tone}>{OUTCOMES[row.result].words}</StatusLabel>
    ),
  },
  {
    id: 'tokens',
    header: 'Tokens in / out',
    minWidth: 9,
    align: 'end',
    cell: (row) =>
      row.input_tokens === null
        ? NO_VALUE
        : `${formatNumber(row.input_tokens)} / ${formatNumber(row.output_tokens)}`,
  },
  {
    id: 'cost',
    header: 'Cost',
    minWidth: 7,
    align: 'end',
    cell: (row) =>
      row.cost ? formatMoney(Number(row.cost.amount_micros), row.cost.currency) : NO_VALUE,
  },
  {
    id: 'time',
    header: 'Time taken',
    minWidth: 7,
    align: 'end',
    cell: (row) => timeWords(row.total_ms),
  },
];

type LookFor = 'request' | 'person' | 'conversation';
type Filters = {
  agent_id: string;
  task: string;
  target_id: string;
  result: Outcome | '';
  period: Period;
};
type Found = { user_digest?: string; conversation_digest?: string };

const NO_FILTERS: Filters = { agent_id: '', task: '', target_id: '', result: '', period: '7' };

export function LogScreen(props: ScreenProps) {
  const projectId = projectOf(props);
  // The page with the alerts leads here, with what to look at.
  const [filters, setFilters] = useState(() => ({
    ...NO_FILTERS,
    agent_id: props.query.get('agent') ?? '',
    task: props.query.get('task') ?? '',
  }));
  const [kind, setKind] = useState<LookFor>('request');
  const [text, setText] = useState('');
  const [found, setFound] = useState<Found>(() => {
    const user = props.query.get('user');
    return user ? { user_digest: user } : {};
  });
  // A cost leads to its request.
  const [opened, setOpened] = useState<string | null>(() => props.query.get('entry'));
  const [problem, setProblem] = useState<Problem | null>(null);
  const state = useLogState();
  const set = (values: Partial<Filters>) => setFilters((old) => ({ ...old, ...values }));

  const query = useMemo(() => {
    const since = startOf(filters.period);
    return {
      ...(projectId ? { project_id: projectId } : {}),
      ...(since ? { since } : {}),
      ...(filters.agent_id ? { agent_id: filters.agent_id } : {}),
      ...(filters.target_id ? { target_id: filters.target_id } : {}),
      ...(filters.result ? { result: filters.result } : {}),
      ...(filters.task === UNKNOWN_TASK
        ? { unknown_task: 'true' }
        : filters.task
          ? { task: filters.task }
          : {}),
      ...found,
    };
  }, [projectId, filters, found]);

  const rows = useCursorRows<LogEntry>(
    async ({ cursor, limit, signal }) => {
      const page = await unwrap(
        engine.GET('/api/v1/router/log', {
          params: { query: { ...asQuery(query), limit, ...(cursor ? { cursor } : {}) } },
          signal,
        }),
      );
      return { items: page.items, nextCursor: page.next_cursor };
    },
    [query],
  );

  async function lookFor(event: FormEvent) {
    event.preventDefault();
    const wanted = text.trim();
    setProblem(null);
    if (!wanted) return setFound({});
    if (kind === 'request') return setOpened(wanted);
    try {
      const digests = await unwrap(
        engine.POST('/api/v1/router/log/digests', { body: { text: wanted } }),
      );
      setFound(
        kind === 'person'
          ? { user_digest: digests.user_digest }
          : { conversation_digest: digests.conversation_digest },
      );
    } catch (error) {
      setProblem(toProblem(error));
    }
  }

  async function save(format: 'csv' | 'jsonl') {
    setProblem(null);
    try {
      const day = new Date().toISOString().slice(0, 10);
      const path = '/api/v1/router/log/export';
      await saveFile(path, { ...query, format }, `Decision log ${day}.${format}`);
    } catch (error) {
      setProblem(toProblem(error));
    }
  }

  const narrowed = found.user_digest || found.conversation_digest;
  return (
    <RouterFrame
      active="/router/log"
      projectId={projectId}
      actions={
        <MenuButton
          label="Save as a file"
          icon="download"
          items={[
            { label: 'Table for a spreadsheet (CSV)', onSelect: () => void save('csv') },
            { label: 'Everything, one line each (JSONL)', onSelect: () => void save('jsonl') },
          ]}
        />
      }
    >
      {state.status === 'ready' && <LogNotices log={state.data} />}
      {problem && <ErrorState problem={problem} compact />}
      <Card
        title="Decisions"
        actions={
          <Button icon="refresh" onClick={rows.reload}>
            Show the newest
          </Button>
        }
      >
        <div className="nx-stack">
          <Selects filters={filters} set={set} />
          <form onSubmit={lookFor}>
            <Toolbar label="Look for one ID">
              <SelectField
                label="What to look for"
                hideLabel
                value={kind}
                onChange={setKind}
                options={[
                  { value: 'request', label: 'ID of a request' },
                  { value: 'person', label: 'ID of a person' },
                  { value: 'conversation', label: 'ID of a conversation' },
                ]}
              />
              <SearchField
                label={`ID of the ${kind}`}
                placeholder="Enter the whole ID"
                value={text}
                onChange={setText}
              />
              <Button type="submit">Look for it</Button>
            </Toolbar>
          </form>
          {narrowed && (
            <Notice
              tone="info"
              title={`Only the requests of one ${found.user_digest ? 'person' : 'conversation'} are shown`}
              action={
                <Button
                  onClick={() => {
                    setFound({});
                    setText('');
                  }}
                >
                  Show all again
                </Button>
              }
            >
              The log does not hold the ID itself, only a digest of it.
            </Notice>
          )}
          <DataTable
            label="Decisions of the router"
            columns={COLUMNS}
            rows={rows}
            rowId={(row) => row.id}
            onOpenRow={(row) => setOpened(row.id)}
            whenEmpty={
              <EmptyState title="No request fits">
                Change the filters, or let an agent send a request.
              </EmptyState>
            }
          />
        </div>
      </Card>
      <Load state={state} loadingLabel="Looking at the log">
        {(log) => (
          <LogTimeCard log={log} onChanged={() => state.status === 'ready' && state.reload()} />
        )}
      </Load>
      <LogEntryPanel entryId={opened} onClose={() => setOpened(null)} />
    </RouterFrame>
  );
}

function asQuery(query: Record<string, string>) {
  const { result, unknown_task, ...rest } = query;
  return {
    ...rest,
    ...(result ? { result: [result as Outcome] } : {}),
    ...(unknown_task ? { unknown_task: true } : {}),
  };
}

/** The lists of the filters. While they load, or when that fails, the log is still there. */
function Selects(props: { filters: Filters; set: (values: Partial<Filters>) => void }) {
  const { filters, set } = props;
  const agents = useRequest(
    (signal) => unwrap(engine.GET('/api/v1/router/agents', { signal })),
    [],
  );
  const models = useRequest(
    (signal) => unwrap(engine.GET('/api/v1/router/targets', { signal })),
    [],
  );
  const policy = useRequest(
    (signal) => unwrap(engine.GET('/api/v1/router/policy', { signal })),
    [],
  );
  const loaded = <T,>(state: { status: string; data?: T }): T | undefined => state.data;
  const tasks: Schemas['RoutingTask'][] = loaded(policy)?.active.version.policy?.tasks ?? [];
  return (
    <Toolbar label="Filters">
      <SelectField
        label="Period"
        hideLabel
        value={filters.period}
        onChange={(period) => set({ period })}
        options={PERIODS}
      />
      <SelectField
        label="Agent"
        hideLabel
        value={filters.agent_id}
        onChange={(agent_id) => set({ agent_id })}
        options={[
          { value: '', label: 'All agents' },
          ...(loaded(agents) ?? []).map(({ agent }) => ({ value: agent.id, label: agent.name })),
        ]}
      />
      <SelectField
        label="Task"
        hideLabel
        value={filters.task}
        onChange={(task) => set({ task })}
        options={[
          { value: '', label: 'All tasks' },
          ...tasks.map(({ name }) => ({ value: name, label: name })),
          { value: UNKNOWN_TASK, label: 'Tasks that the policy does not know' },
        ]}
      />
      <SelectField
        label="Model"
        hideLabel
        value={filters.target_id}
        onChange={(target_id) => set({ target_id })}
        options={[
          { value: '', label: 'All models' },
          ...(loaded(models) ?? []).map(({ target }) => ({ value: target.id, label: target.name })),
        ]}
      />
      <SelectField
        label="Result"
        hideLabel
        value={filters.result}
        onChange={(result) => set({ result })}
        options={[
          { value: '', label: 'All results' },
          ...Object.entries(OUTCOMES).map(([value, { words }]) => ({
            value: value as Outcome,
            label: words,
          })),
        ]}
      />
    </Toolbar>
  );
}
