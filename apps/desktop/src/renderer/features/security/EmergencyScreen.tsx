/**
 * Emergency access (ADM-11): anybody who is signed in can use a code here. Admins make the codes, see who used
 * one, and read the report. What it opens and what it never opens is decided in the engine.
 */
import { type Schemas, unwrap } from '@nexgile/api-client';
import {
  Button,
  Card,
  CodeView,
  type Column,
  ConfirmDialog,
  DataTable,
  Dialog,
  EmptyState,
  ErrorState,
  Form,
  formatDateTime,
  formatNumber,
  KeyValueList,
  Load,
  Notice,
  type Problem,
  StatusLabel,
  TextField,
  toProblem,
  useForm,
  useRequest,
} from '@nexgile/ui';
import { useState } from 'react';
import { engine } from '../../app/engine';
import { useMe } from './rights';
import { SecurityFrame } from './SecurityFrame';
import { save } from './save';
import { actionWords, RESULTS } from './words';

type Emergency = Schemas['EmergencyView'];
type Use = Schemas['EmergencyUseView'];
type Code = Schemas['EmergencyCodeView'];
type Report = Schemas['EmergencyReport'];

const ENDED: Record<string, string> = {
  time: 'The time was over',
  person: 'They ended it',
  admin: 'An admin ended it',
  signed_out: 'They signed out',
};
const ALERTS: Record<string, string> = {
  waiting: 'not sent yet, the app keeps trying',
  sent: 'sent',
  given_up: 'never arrived',
  no_address: 'not sent, because there is no address for alerts',
};

/** What somebody may do changes when the emergency access begins or ends, so everything loads again. */
export function EmergencyScreen() {
  const [round, setRound] = useState(0);
  return <Content key={round} onChanged={() => setRound((before) => before + 1)} />;
}

function Content({ onChanged }: { onChanged: () => void }) {
  const me = useMe();
  const mine = useRequest(
    (signal) => unwrap(engine.GET('/api/v1/security/emergency/mine', { signal })),
    [],
  );
  return (
    <SecurityFrame active="/security/emergency" me={me}>
      <Card title="Use emergency access">
        <Load state={mine} loadingLabel="Looking whether it runs">
          {(found) =>
            found.use ? (
              <RunsNow use={found.use} onEnded={onChanged} />
            ) : (
              <Start minutes={found.lasts_minutes} onStarted={onChanged} />
            )
          }
        </Load>
      </Card>
      {me.can('manage', null) && (
        <ForAdmins running={mine.status === 'ready' && mine.data.use !== null} />
      )}
    </SecurityFrame>
  );
}

function RunsNow({ use, onEnded }: { use: Use; onEnded: () => void }) {
  const [problem, setProblem] = useState<Problem | null>(null);
  async function end() {
    setProblem(null);
    try {
      await unwrap(engine.DELETE('/api/v1/security/emergency/mine'));
      onEnded();
    } catch (error) {
      setProblem(toProblem(error));
    }
  }
  return (
    <Notice
      tone="warn"
      title={`Your emergency access runs until ${formatDateTime(use.ends_at, { seconds: true })}.`}
    >
      <div className="nx-stack">
        <p>
          Everything you do is marked in the activity log, and another admin reads a report about
          it. You cannot approve anything now, whatever your roles are.
        </p>
        {problem && <ErrorState problem={problem} compact />}
        <div className="nx-row">
          <Button onClick={() => void end()}>End it now</Button>
        </div>
      </div>
    </Notice>
  );
}

function Start({ minutes, onStarted }: { minutes: number; onStarted: () => void }) {
  const form = useForm({
    initial: { code: '', why: '' },
    validate: ({ code, why }) => ({
      code: code.trim() ? null : 'Enter the code.',
      why: why.trim().length >= 10 ? null : 'Say why, in 10 letters or more.',
    }),
    onSubmit: async ({ code, why }) => {
      const body = { code: code.trim(), why: why.trim() };
      await unwrap(engine.POST('/api/v1/security/emergency/mine', { body }));
      onStarted();
    },
  });
  return (
    <div className="nx-stack">
      <p>
        For when something has to happen now, and nobody with the right role is there. For {minutes}{' '}
        minutes you may do what an Admin and a Builder may do, but not approve. An alert goes out at
        once, everything you do is marked, and it ends by itself.
      </p>
      <Form form={form} submitLabel="Begin emergency access">
        <TextField
          label="Code"
          autoComplete="off"
          hint="An admin keeps it in a safe place. It works once. Small letters and spaces do not matter."
          {...form.field('code')}
        />
        <TextField
          label="Why do you need it?"
          hint="It is in the alert and in the report. Do not write anything about customers."
          maxLength={250}
          {...form.field('why')}
        />
      </Form>
    </div>
  );
}

// -- for admins ---------------------------------------------------------------------------------------- //

function ForAdmins({ running }: { running: boolean }) {
  const emergency = useRequest(
    (signal) => unwrap(engine.GET('/api/v1/security/emergency', { signal })),
    [],
  );
  const blocked = running ? 'Not during your own emergency access.' : null;
  return (
    <Load state={emergency} loadingLabel="Loading the codes and the reports">
      {(found) => (
        <>
          <Uses found={found} blocked={blocked} onChanged={emergency.reload} />
          <Codes codes={found.codes} blocked={blocked} onChanged={emergency.reload} />
        </>
      )}
    </Load>
  );
}

interface AdminProps {
  /** Why an admin cannot change anything here now. */
  blocked: string | null;
  onChanged: () => void;
}

function stateOf(use: Use) {
  if (!use.ended_at) return <StatusLabel tone="bad">Runs now</StatusLabel>;
  if (!use.checked_at) return <StatusLabel tone="warn">Report not read</StatusLabel>;
  return <StatusLabel tone="good">Report read by {use.checked_by}</StatusLabel>;
}

function Uses({ found, blocked, onChanged }: AdminProps & { found: Emergency }) {
  const [open, setOpen] = useState<Use | null>(null);
  const columns: Array<Column<Use>> = [
    {
      id: 'who',
      header: 'Who',
      cell: (row) => (row.signed_in ? row.name : `${row.name} (not signed in)`),
      minWidth: 10,
      grow: 1,
    },
    { id: 'when', header: 'Began', cell: (row) => formatDateTime(row.started_at), minWidth: 9 },
    { id: 'why', header: 'Why', cell: (row) => row.why, minWidth: 12, grow: 2 },
    { id: 'state', header: 'State', cell: stateOf, minWidth: 11 },
    {
      id: 'report',
      header: 'Report',
      cell: (row) => (
        <Button
          size="small"
          aria-label={`Open the report about ${row.name}, ${formatDateTime(row.started_at)}`}
          onClick={() => setOpen(row)}
        >
          Open
        </Button>
      ),
      minWidth: 6,
    },
  ];
  return (
    <Card title="Who used it">
      <div className="nx-stack">
        {found.is_often && (
          <Notice
            tone="warn"
            title={`It was used ${formatNumber(found.lately)} times in the last ${found.lately_days} days.`}
          >
            An emergency is rare. Perhaps somebody needs a role, or a second admin.
          </Notice>
        )}
        <DataTable
          label="Who used emergency access"
          layout="fit"
          rows={found.uses}
          rowId={(row) => row.id}
          columns={columns}
          whenEmpty={<EmptyState title="Nobody used it in the last year" />}
        />
      </div>
      <Dialog
        open={open !== null}
        size="large"
        title={`Emergency access of ${open?.name ?? ''}`}
        onClose={() => setOpen(null)}
      >
        {open && (
          <ReportOf
            use={open}
            blocked={blocked}
            onChanged={() => {
              setOpen(null);
              onChanged();
            }}
          />
        )}
      </Dialog>
    </Card>
  );
}

function ReportOf({ use, blocked, onChanged }: AdminProps & { use: Use }) {
  const params = { path: { use_id: use.id } };
  const report = useRequest(
    (signal) => unwrap(engine.GET('/api/v1/security/emergency/uses/{use_id}', { params, signal })),
    [use.id],
  );
  const [problem, setProblem] = useState<Problem | null>(null);
  async function run(action: () => Promise<unknown>, then?: () => void) {
    setProblem(null);
    try {
      await action();
      then?.();
    } catch (error) {
      setProblem(toProblem(error));
    }
  }
  async function download() {
    const query = { text: use.id, format: 'csv' as const };
    const content = await unwrap(
      engine.GET('/api/v1/security/activity/export', { params: { query }, parseAs: 'text' }),
    );
    // Reading an answer as text drops the mark that tells a spreadsheet it is UTF-8.
    save(`emergency-access-${use.id}.csv`, `\ufeff${String(content).replace(/^\ufeff/, '')}`);
  }
  return (
    <Load state={report} loadingLabel="Making the report">
      {(found) => (
        <div className="nx-stack">
          <Facts report={found} />
          {problem && <ErrorState problem={problem} compact />}
          <div className="nx-row">
            {found.use.ended_at ? (
              !found.use.checked_at && (
                <Button
                  variant="primary"
                  blockedReason={blocked}
                  onClick={() =>
                    void run(
                      () =>
                        unwrap(
                          engine.POST('/api/v1/security/emergency/uses/{use_id}/checked', {
                            params,
                          }),
                        ),
                      onChanged,
                    )
                  }
                >
                  I have read this report
                </Button>
              )
            ) : (
              <Button
                variant="danger"
                blockedReason={blocked}
                onClick={() =>
                  void run(
                    () =>
                      unwrap(
                        engine.POST('/api/v1/security/emergency/uses/{use_id}/end', { params }),
                      ),
                    onChanged,
                  )
                }
              >
                End it now
              </Button>
            )}
            <Button onClick={() => void run(download)}>Save all entries as CSV</Button>
          </div>
        </div>
      )}
    </Load>
  );
}

function Facts({ report }: { report: Report }) {
  const { use } = report;
  const ended = use.ended_at
    ? `${formatDateTime(use.ended_at)}. ${ENDED[use.ended_because ?? ''] ?? ''}.`
    : `It runs until ${formatDateTime(use.ends_at)}.`;
  return (
    <>
      <KeyValueList
        items={[
          {
            label: 'Who',
            value: use.signed_in
              ? use.name
              : `${use.name}. They were not signed in, so this is only what they typed.`,
          },
          { label: 'Why', value: use.why },
          { label: 'Code from', value: use.place },
          { label: 'Began', value: formatDateTime(use.started_at) },
          { label: 'Ended', value: ended },
          {
            label: 'Alerts',
            value: report.alerts
              .map(
                (one) =>
                  `${one.about === 'security.emergency_started' ? 'At the start' : 'At the end'}: ${ALERTS[one.state] ?? one.state}`,
              )
              .join('. '),
          },
        ]}
      />
      <DataTable
        label="What happened, added up"
        layout="fit"
        rows={report.done}
        rowId={(row) => `${row.action} ${row.result}`}
        columns={[
          { id: 'what', header: 'What', cell: (row) => actionWords(row.action), grow: 3 },
          {
            id: 'result',
            header: 'Result',
            cell: (row) => (
              <StatusLabel tone={RESULTS[row.result].tone}>{RESULTS[row.result].words}</StatusLabel>
            ),
          },
          { id: 'count', header: 'Times', cell: (row) => formatNumber(row.count), align: 'end' },
        ]}
      />
      <DataTable
        label="The newest entries"
        layout="fit"
        rows={report.entries}
        rowId={(row) => String(row.number)}
        columns={[
          {
            id: 'at',
            header: 'Time',
            cell: (row) => formatDateTime(row.at, { seconds: true }),
            minWidth: 10,
          },
          { id: 'what', header: 'What', cell: (row) => actionWords(row.action), grow: 1 },
          { id: 'object', header: 'Where', cell: (row) => row.object_id, minWidth: 12, grow: 2 },
        ]}
      />
      <p>
        What they changed stays as it is. Look above all at new roles for groups, and at new keys. A
        job that they started goes on.
      </p>
    </>
  );
}

function Codes({ codes, blocked, onChanged }: AdminProps & { codes: readonly Code[] }) {
  const [adding, setAdding] = useState(false);
  const [made, setMade] = useState<string | null>(null);
  const [removing, setRemoving] = useState<Code | null>(null);
  const columns: Array<Column<Code>> = [
    { id: 'place', header: 'Where it is', cell: (row) => row.place, minWidth: 12, grow: 2 },
    { id: 'by', header: 'Made by', cell: (row) => row.made_by, minWidth: 9, grow: 1 },
    { id: 'at', header: 'Made', cell: (row) => formatDateTime(row.made_at), minWidth: 9 },
    {
      id: 'state',
      header: 'State',
      cell: (row) =>
        row.used_at ? (
          <StatusLabel tone="quiet">Used {formatDateTime(row.used_at)}</StatusLabel>
        ) : (
          <StatusLabel tone="good">Ready</StatusLabel>
        ),
      minWidth: 9,
    },
    {
      id: 'remove',
      header: 'Change',
      cell: (row) => (
        <Button
          size="small"
          aria-label={`Remove the code: ${row.place}`}
          blockedReason={blocked}
          onClick={() => setRemoving(row)}
        >
          Remove
        </Button>
      ),
      minWidth: 7,
    },
  ];
  return (
    <Card
      title="Codes"
      actions={
        <Button icon="add" blockedReason={blocked} onClick={() => setAdding(true)}>
          Make a code
        </Button>
      }
    >
      <div className="nx-stack">
        <p>
          Print a code and keep it where people find it in an emergency, such as a safe. Whoever has
          one can use it, also when the login service does not work. Each works once, so make a new
          one after each use.
        </p>
        <DataTable
          label="Codes for emergency access"
          layout="fit"
          rows={codes}
          rowId={(row) => row.id}
          columns={columns}
          whenEmpty={
            <EmptyState title="There is no code">
              Without one, nobody can come in when the login service is down.
            </EmptyState>
          }
        />
      </div>
      <Dialog open={adding} title="Make a code" onClose={() => setAdding(false)}>
        <CodeForm
          onCancel={() => setAdding(false)}
          onMade={(code) => {
            setAdding(false);
            setMade(code);
            onChanged();
          }}
        />
      </Dialog>
      <Dialog open={made !== null} title="Your new code" onClose={() => setMade(null)}>
        <div className="nx-stack">
          <Notice tone="warn" title="Write it down or print it now. It is not shown again." />
          <CodeView label="Code for emergency access" text={made ?? ''} />
        </div>
      </Dialog>
      <ConfirmDialog
        open={removing !== null}
        title={`Remove the code “${removing?.place ?? ''}”?`}
        confirmLabel="Remove the code"
        onClose={() => setRemoving(null)}
        onConfirm={async () => {
          if (!removing) return;
          const params = { path: { code_id: removing.id } };
          await unwrap(engine.DELETE('/api/v1/security/emergency/codes/{code_id}', { params }));
          setRemoving(null);
          onChanged();
        }}
      >
        It does not work any more. The reports about its use stay.
      </ConfirmDialog>
    </Card>
  );
}

function CodeForm({ onMade, onCancel }: { onMade: (code: string) => void; onCancel: () => void }) {
  const form = useForm({
    initial: { place: '' },
    validate: ({ place }) => ({
      place: place.trim().length >= 2 ? null : 'Say where the code will be.',
    }),
    onSubmit: async ({ place }) => {
      const body = { place: place.trim() };
      onMade((await unwrap(engine.POST('/api/v1/security/emergency/codes', { body }))).code);
    },
  });
  return (
    <Form form={form} submitLabel="Make the code" onCancel={onCancel}>
      <TextField
        label="Where will you keep it?"
        hint="For example “Safe on the second floor”. The alert names it."
        maxLength={100}
        {...form.field('place')}
      />
    </Form>
  );
}
