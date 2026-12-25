/**
 * The admin console (ADM-6): how each part of the app is, GPU memory, version, copies, and what an admin
 * can do about it. It shows states, numbers and times, and never a document or a project.
 */
import { type Schemas, unwrap } from '@nexgile/api-client';
import {
  Button,
  Card,
  type Column,
  ConfirmDialog,
  DataTable,
  EmptyState,
  formatDateTime,
  formatDuration,
  formatMemory,
  formatNumber,
  KeyValueList,
  Load,
  Notice,
  plural,
  StatusLabel,
  type Tone,
  useRequest,
} from '@nexgile/ui';
import { type ReactNode, useEffect, useState } from 'react';
import { engine } from '../../app/engine';
import { useMe } from './rights';
import { SecurityFrame } from './SecurityFrame';
import { actionWords, RESULTS } from './words';

type Console = Schemas['ConsoleView'];
type Part = Schemas['ConsolePart'];
type Gpu = Schemas['ConsoleGpu'];
type Done = Schemas['ConsoleEntry'];
type LongAction = Schemas['ConsoleJob']['action'];

const POLL_SECONDS = 15;
const POLL_SECONDS_WHILE_IT_RUNS = 3;
export const COMMAND = 'python -m nx_engine.modules.security.console.command';

const STATES: Record<NonNullable<Part['state']>, { tone: Tone; words: string }> = {
  works: { tone: 'good', words: 'Works' },
  care: { tone: 'warn', words: 'Look at it' },
  broken: { tone: 'bad', words: 'Broken' },
  off: { tone: 'quiet', words: 'Off' },
  no_answer: { tone: 'bad', words: 'No answer' },
};

const LONG: Record<LongAction, { title: string; explains: string }> = {
  check_log: {
    title: 'Check the whole activity log',
    explains:
      'The app reads every entry and compares it with the next one. This can take minutes. Work goes on meanwhile, and the result is noted in the log.',
  },
  test_backup: {
    title: 'Test the latest copy',
    explains:
      'The app opens the latest copy of the database with the key of today and reads all of it. This can take minutes. Nothing is restored, and your data stays as it is.',
  },
};

const TEST_ON_SERVER =
  'The server restores its latest backup beside the real data, compares both, and removes it again. This can take hours. Your data stays as it is.';

export function ConsoleScreen() {
  const me = useMe();
  const state = useRequest(
    (signal) => unwrap(engine.GET('/api/v1/security/console', { signal })),
    [],
  );
  const { reload } = state;
  const isRunning = state.status === 'ready' && state.data.running.length > 0;
  useEffect(() => {
    const seconds = isRunning ? POLL_SECONDS_WHILE_IT_RUNS : POLL_SECONDS;
    const timer = setInterval(reload, seconds * 1000);
    return () => clearInterval(timer);
  }, [reload, isRunning]);
  return (
    <SecurityFrame active="/security/console" me={me}>
      <Load state={state} loadingLabel="Asking all parts of the app">
        {(view) => (
          <>
            <Running view={view} />
            <Parts view={view} seenAt={state.status === 'ready' ? state.at : 0} onAsked={reload} />
            <Capacity view={view} />
            <About view={view} />
            <Actions view={view} onDone={reload} />
          </>
        )}
      </Load>
      {state.status === 'error' && (
        <p>
          On a team server, somebody with access to the machine gets the same information with{' '}
          <code>{COMMAND}</code>.
        </p>
      )}
    </SecurityFrame>
  );
}

// -- parts ------------------------------------------------------------------------------------- //

/** By the clock of the engine, because the one of this computer may be wrong. */
function age(view: Console, at: string): number {
  return Math.max(0, (Date.parse(view.now) - Date.parse(at)) / 1000);
}

function Age({ view, at, more = 0 }: { view: Console; at: string | null; more?: number }) {
  if (!at) return <>Never</>;
  const seconds = Math.round(age(view, at) + more);
  const words = seconds < 1 ? 'Now' : `${formatDuration(seconds)} ago`;
  if (seconds <= 3 * view.ask_every_seconds) return <>{words}</>;
  return (
    <StatusLabel tone="warn" icon="stateWaiting">
      Old: {words}
    </StatusLabel>
  );
}

function State({ state }: { state: Part['state'] }) {
  if (!state) return <>Not known yet</>;
  return <StatusLabel tone={STATES[state].tone}>{STATES[state].words}</StatusLabel>;
}

function summary(parts: Part[]): { tone: 'bad' | 'warn' | 'good' | 'info'; title: string } {
  const count = (...states: Array<Part['state']>) =>
    parts.filter((part) => states.includes(part.state)).length;
  const [broken, care, unknown] = [count('broken', 'no_answer'), count('care'), count(null)];
  if (broken)
    return {
      tone: 'bad',
      title: `${plural(broken, 'part does', 'parts do')} not work${care ? `, and ${plural(care, 'needs', 'need')} a look` : ''}.`,
    };
  if (care) return { tone: 'warn', title: `${plural(care, 'part needs', 'parts need')} a look.` };
  if (unknown) return { tone: 'info', title: 'The app is still asking its parts.' };
  return { tone: 'good', title: 'All parts work.' };
}

function Parts(props: { view: Console; seenAt: number; onAsked: () => void }) {
  const { view } = props;
  const [busy, setBusy] = useState(false);
  const [failed, setFailed] = useState(false);
  // When the engine stops answering, the last view stays, and its ages go on.
  const more = Math.max(0, (Date.now() - props.seenAt) / 1000);
  const columns: Array<Column<Part>> = [
    { id: 'title', header: 'Part', cell: (row) => row.title, minWidth: 11 },
    {
      id: 'state',
      header: 'State',
      cell: (row) => <State state={row.state} />,
      minWidth: 8,
    },
    {
      id: 'says',
      header: 'What it says',
      cell: (row) => (
        <>
          {row.says}
          {row.next_step && row.state !== 'off' && <div className="nx-hint">{row.next_step}</div>}
        </>
      ),
      minWidth: 18,
      grow: 3,
    },
    {
      id: 'answered',
      header: 'Answered',
      cell: (row) => <Age view={view} at={row.answered_at} more={more} />,
      minWidth: 8,
    },
    {
      id: 'problem',
      header: 'Last problem',
      cell: (row) =>
        row.last_problem
          ? `${formatDateTime(row.last_problem.at)}: ${row.last_problem.says}`
          : 'None since the start',
      minWidth: 14,
      grow: 2,
    },
  ];
  async function ask() {
    setBusy(true);
    setFailed(false);
    try {
      await unwrap(engine.POST('/api/v1/security/console/ask', {}));
    } catch {
      setFailed(true);
    } finally {
      setBusy(false);
      props.onAsked();
    }
  }
  const { tone, title } = summary(view.parts);
  return (
    <Card
      title="Parts of the app"
      actions={
        <Button icon="refresh" busy={busy} onClick={() => void ask()}>
          Ask all parts now
        </Button>
      }
    >
      <div className="nx-stack">
        <Notice tone={tone} title={title} />
        {failed && <Notice tone="bad" title="The parts could not be asked. Try again." />}
        <DataTable
          label="Parts of the app"
          layout="fit"
          rows={view.parts}
          rowId={(row) => row.id}
          columns={columns}
        />
      </div>
    </Card>
  );
}

// -- GPU memory ---------------------------------------------------------------------------------- //

const bytes = (value: string | number | null) =>
  value === null ? 'Not known' : formatMemory(Number(value));

const GPU_COLUMNS: Array<Column<Gpu>> = [
  { id: 'name', header: 'GPU', cell: (row) => row.name, minWidth: 14, grow: 2 },
  { id: 'total', header: 'Memory', cell: (row) => bytes(row.total_bytes), align: 'end' },
  { id: 'used', header: 'Used', cell: (row) => bytes(row.used_bytes), align: 'end' },
  { id: 'free', header: 'Free', cell: (row) => bytes(row.free_bytes), align: 'end' },
];

const number = (value: number | null) => (value === null ? 'Not known' : formatNumber(value));

function Capacity({ view }: { view: Console }) {
  const found = view.capacity;
  return (
    <Card title="GPU memory">
      {found ? (
        <div className="nx-stack">
          {found.gpus.length > 0 ? (
            <DataTable
              label="GPU memory"
              layout="fit"
              rows={found.gpus.map((gpu, index) => ({ ...gpu, index }))}
              rowId={(row) => String(row.index)}
              columns={GPU_COLUMNS}
            />
          ) : (
            <EmptyState title="No GPU here">
              The engine runs on a computer without a GPU that the app can use.
            </EmptyState>
          )}
          <KeyValueList
            items={[
              { label: 'Training runs at work', value: number(found.runs_at_work) },
              { label: 'Training runs that wait', value: number(found.runs_waiting) },
              { label: 'Model servers that are ready', value: number(found.model_servers) },
              { label: 'Measured', value: <Age view={view} at={found.measured_at} /> },
            ]}
          />
          <p className="nx-hint">
            “Used” counts this app and all other programs. The runs are those of all projects.
          </p>
        </div>
      ) : (
        <EmptyState title="Not known yet">The app is still asking for the GPU.</EmptyState>
      )}
    </Card>
  );
}

// -- version and copies --------------------------------------------------------------------------- //

function About({ view }: { view: Console }) {
  const copies = view.backups;
  const items: Array<{ label: string; value: ReactNode }> = [
    { label: 'Version', value: view.version },
    {
      label: 'Updates',
      value: view.is_server
        ? 'A new version comes with the Helm chart: helm upgrade.'
        : 'The app looks for them itself. See Settings.',
    },
    { label: 'Licence', value: 'This version needs no licence key and checks none.' },
    { label: 'Engine started', value: formatDateTime(view.started_at) },
    {
      label: 'Copies of the database',
      value: copies ? (
        <>
          {copies.last_at &&
            `${copies.count === null ? 'The' : `${plural(copies.count, 'copy', 'copies')}, the`} last one ${formatDateTime(copies.last_at)}. `}
          {copies.says} {copies.next_step}
        </>
      ) : (
        'Not known, because the workspace is not open.'
      ),
    },
  ];
  if (copies?.last_at) items.push({ label: 'Last test of a copy', value: <Tested view={view} /> });
  if (view.is_server)
    items.push({
      label: 'When this page is down',
      value: (
        <>
          On the machine of the server: <code>{COMMAND}</code>
        </>
      ),
    });
  return (
    <Card title="Version and copies">
      <KeyValueList items={items} />
    </Card>
  );
}

function Tested({ view }: { view: Console }) {
  const copies = view.backups;
  if (!copies?.tested_at) return <StatusLabel tone="warn">Never tested</StatusLabel>;
  return (
    <StatusLabel tone={copies.test_was_good ? 'good' : 'bad'}>
      {copies.test_was_good ? 'Good' : 'The copy is damaged'}, {formatDateTime(copies.tested_at)}
    </StatusLabel>
  );
}

// -- actions ----------------------------------------------------------------------------------------- //

function Running({ view }: { view: Console }) {
  return view.running.map((one) => (
    <Notice
      key={one.job_id}
      tone="info"
      title={`“${LONG[one.action].title}” is running. ${one.started_by} started it at ${formatDateTime(one.started_at)}.`}
    />
  ));
}

type Asked = LongAction | 'sign_out';

function Actions({ view, onDone }: { view: Console; onDone: () => void }) {
  const [asked, setAsked] = useState<Asked | null>(null);
  const runs = (action: LongAction) => view.running.some((one) => one.action === action);
  const long = asked && asked !== 'sign_out' ? asked : null;
  const close = () => setAsked(null);
  const why = (action: LongAction) => (runs(action) ? 'It is running already.' : null);
  return (
    <Card title="What you can do">
      <div className="nx-stack">
        <div className="nx-row">
          <Button blockedReason={why('check_log')} onClick={() => setAsked('check_log')}>
            {LONG.check_log.title}
          </Button>
          <Button
            blockedReason={
              view.backups?.last_at ? why('test_backup') : 'There is no copy to test yet.'
            }
            onClick={() => setAsked('test_backup')}
          >
            {LONG.test_backup.title}
          </Button>
          {view.people_sign_in && (
            <Button variant="danger" onClick={() => setAsked('sign_out')}>
              Sign everybody out
            </Button>
          )}
        </div>
        <DataTable
          label="What admins did here last"
          layout="fit"
          rows={view.latest.map((one, index) => ({ ...one, index }))}
          rowId={(row) => String(row.index)}
          columns={DONE_COLUMNS}
          whenEmpty={<EmptyState title="Nobody has done anything here yet" />}
        />
      </div>
      <ConfirmDialog
        open={long !== null}
        title={long ? `${LONG[long].title}?` : ''}
        confirmLabel="Start"
        onClose={close}
        onConfirm={async () => {
          if (!long) return;
          const params = { path: { action: long } };
          await unwrap(engine.POST('/api/v1/security/console/actions/{action}', { params }));
          close();
          onDone();
        }}
      >
        {long === 'test_backup' && view.is_server ? TEST_ON_SERVER : long && LONG[long].explains}
      </ConfirmDialog>
      <ConfirmDialog
        open={asked === 'sign_out'}
        title="Sign everybody out?"
        confirmLabel="Sign everybody out"
        danger
        onClose={close}
        onConfirm={async () => {
          await unwrap(engine.POST('/api/v1/security/console/sign-everybody-out', {}));
          close();
          onDone();
        }}
      >
        Everybody but you has to sign in again, and may lose what they have not saved. Jobs go on.
        Somebody whose account at the login service is still open can come back. Close that account
        there first.
      </ConfirmDialog>
    </Card>
  );
}

const DONE: Record<string, string> = {
  'security.console_parts_asked': 'Asked all parts',
  'security.console_log_check': LONG.check_log.title,
  'security.console_backup_test': LONG.test_backup.title,
  'security.console_everybody_signed_out': 'Signed everybody out',
};

const DONE_COLUMNS: Array<Column<Done & { index: number }>> = [
  { id: 'at', header: 'Time', cell: (row) => formatDateTime(row.at), minWidth: 11 },
  { id: 'by', header: 'Who', cell: (row) => row.by, minWidth: 9 },
  {
    id: 'action',
    header: 'What',
    cell: (row) => DONE[row.action] ?? actionWords(row.action),
    minWidth: 14,
    grow: 2,
  },
  {
    id: 'result',
    header: 'Result',
    cell: (row) => (
      <StatusLabel tone={RESULTS[row.result].tone}>{RESULTS[row.result].words}</StatusLabel>
    ),
    minWidth: 8,
  },
];
