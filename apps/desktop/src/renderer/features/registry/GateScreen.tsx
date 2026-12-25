/** One decision: what will change, what speaks for it, and the answer with a reason (REG-4). */
import { type Schemas, unwrap } from '@nexgile/api-client';
import {
  Button,
  Card,
  type Column,
  DataTable,
  Form,
  formatDateTime,
  isProblem,
  KeyValueList,
  Load,
  Notice,
  PageHeader,
  RadioField,
  StatusLabel,
  TextAreaField,
  TextField,
  useForm,
  useRequest,
} from '@nexgile/ui';
import { useState } from 'react';
import { Link } from 'react-router';
import { engine } from '../../app/engine';
import type { ScreenProps } from '../../app/feature';
import { endOfDay, localDate } from './dates';
import { ReasonDialog } from './ReasonDialog';
import { Digest, type Decision, GateStateLabel, gateKindWords } from './words';

type Gate = Schemas['GateView'];
type Evidence = Schemas['EvidenceView'];

const load = (id: string, signal?: AbortSignal) =>
  unwrap(
    engine.GET('/api/v1/registry/gates/{gate_id}', {
      params: { path: { gate_id: id } },
      ...(signal ? { signal } : {}),
    }),
  );

export function GateScreen({ params }: ScreenProps) {
  const id = params.id ?? '';
  const gate = useRequest((signal) => load(id, signal), [id]);
  return (
    <Load state={gate} loadingLabel="Loading the evidence">
      {(loaded) => <Loaded key={loaded.id} loaded={loaded} />}
    </Load>
  );
}

function Loaded({ loaded }: { loaded: Gate }) {
  const [gate, setGate] = useState(loaded);
  const [changed, setChanged] = useState(false);
  const [withdrawing, setWithdrawing] = useState(false);
  const isOpen = gate.state === 'open';

  function show(next: Gate) {
    setGate(next);
    setChanged(false);
    setWithdrawing(false);
  }

  /** The engine refuses an answer to a page that is out of date. Then the new one is shown. */
  async function lookAgain() {
    show(await load(gate.id));
    setChanged(true);
  }

  return (
    <div className="nx-stack">
      <PageHeader
        title={gate.title}
        trail={<Link to="/registry/gates">Decisions</Link>}
        actions={
          <>
            {gate.screen_path && <Link to={gate.screen_path}>Open it</Link>}
            {isOpen && <Button onClick={() => setWithdrawing(true)}>Withdraw the question</Button>}
          </>
        }
      >
        <GateStateLabel gate={gate} /> {gateKindWords(gate.kind)} in {gate.project_name}. Asked by{' '}
        {gate.opened_by}, {formatDateTime(gate.opened_at)}.
      </PageHeader>
      {changed && isOpen && (
        <Notice tone="warn" title="Something on this page changed, so nothing was decided">
          Look at the changes and the evidence again. Then decide.
        </Notice>
      )}
      {gate.decision && <DecisionCard decision={gate.decision} next={gate.screen_path} />}
      {gate.problems.length > 0 && (
        <Notice
          tone="bad"
          title={
            isOpen ? 'It cannot be approved in the normal way' : 'These problems were on the page'
          }
        >
          <ul>
            {gate.problems.map((it) => (
              <li key={it.id}>{it.reason}</li>
            ))}
          </ul>
        </Notice>
      )}
      <Card title="What will change">
        <DataTable
          label="What will change"
          layout="fit"
          columns={changeColumns}
          rows={gate.changes}
          rowId={(row) => row.what}
        />
      </Card>
      <Card title="Evidence">
        <DataTable
          label="Evidence"
          layout="fit"
          columns={evidenceColumns}
          rows={gate.evidence}
          rowId={(row) => `${row.label} ${row.value}`}
        />
      </Card>
      {!gate.decision && <People gate={gate} />}
      {gate.ticket && <TicketCard ticket={gate.ticket} gateId={gate.id} onLooked={show} />}
      <Card title="What exactly the decision is about">
        <KeyValueList
          items={gate.subjects.map((it) => ({
            label: it.name,
            value: (
              <>
                Content <Digest value={it.version} />. The decision holds only for this content.
              </>
            ),
          }))}
        />
      </Card>
      {isOpen && (
        <Answer
          key={`${gate.seen} ${gate.approvals.length}`}
          gate={gate}
          onDecided={show}
          onOutOfDate={lookAgain}
        />
      )}
      {withdrawing && (
        <ReasonDialog
          title="Withdraw the question"
          submitLabel="Withdraw"
          onSubmit={async (reason) =>
            show(
              await unwrap(
                engine.POST('/api/v1/registry/gates/{gate_id}/withdraw', {
                  params: { path: { gate_id: gate.id } },
                  body: { reason },
                }),
              ),
            )
          }
          onClose={() => setWithdrawing(false)}
        >
          <p>The step does not happen. It can be asked for again at any time.</p>
        </ReasonDialog>
      )}
    </div>
  );
}

const LOOK_MS = 1500;

const changeColumns: ReadonlyArray<Column<Schemas['ChangeView']>> = [
  { id: 'what', header: 'What', cell: (row) => row.what, minWidth: 14 },
  { id: 'before', header: 'Now', cell: (row) => row.before ?? 'Nothing' },
  { id: 'after', header: 'After the decision', cell: (row) => row.after ?? 'Nothing' },
];

const evidenceColumns: ReadonlyArray<Column<Evidence>> = [
  { id: 'label', header: 'Evidence', cell: (row) => row.label, minWidth: 14 },
  {
    id: 'value',
    header: 'What was found',
    cell: (row) => (row.screen_path ? <Link to={row.screen_path}>{row.value}</Link> : row.value),
    minWidth: 20,
    grow: 3,
  },
  {
    id: 'result',
    header: 'Result',
    cell: (row) => {
      if (row.is_ok === null) return 'For information';
      return row.is_ok ? (
        <StatusLabel tone="good">Fine</StatusLabel>
      ) : (
        <StatusLabel tone="bad">Not fine</StatusLabel>
      );
    },
    minWidth: 9,
  },
];

function DecisionCard({ decision, next }: { decision: Decision; next: string | null }) {
  return (
    <Card title="The decision">
      <DecisionFacts decision={decision} />
      {decision.is_valid && next && (
        <p>
          <Link to={next}>Go on with this step</Link>
        </p>
      )}
    </Card>
  );
}

export function DecisionFacts({ decision }: { decision: Decision }) {
  const last = decision.approvals.at(-1);
  return (
    <KeyValueList
      items={[
        {
          label: decision.is_approved ? 'Approved' : 'Refused',
          value: decision.by_rule
            ? `${formatDateTime(decision.decided_at)}, without a question. ${decision.decided_by} had allowed this for the model line.`
            : `${formatDateTime(decision.decided_at)}, by ${last ? nameOf(last) : decision.decided_by}`,
        },
        { label: 'Reason', value: decision.reason },
        ...decision.approvals.slice(0, -1).map((it) => ({
          label: `Also approved by ${nameOf(it)}`,
          value: `${formatDateTime(it.at)}. ${it.reason}`,
        })),
        ...(decision.is_automatic
          ? []
          : [
              {
                label: 'Who asked for it',
                value: decision.same_person
                  ? `${decision.requested_by}. No second person looked at it.`
                  : decision.requested_by,
              },
            ]),
        ...(decision.override_by
          ? [
              {
                label: 'Allowed in spite of problems',
                value: `${decision.override_by} answers for it, until ${formatDateTime(decision.override_ends_at)}`,
              },
            ]
          : []),
        ...(decision.ended_at
          ? [
              {
                label: 'Ended',
                value: `${formatDateTime(decision.ended_at)}. ${decision.end_reason ?? ''}`,
              },
            ]
          : []),
      ]}
    />
  );
}

function nameOf(approval: Schemas['ApprovalView']): string {
  return approval.named_by
    ? `${approval.name}, who stood in (named by ${approval.named_by})`
    : approval.name;
}

const STEP_WORDS: Record<Schemas['TicketStep'], string> = {
  new: 'The app is about to make it',
  open: 'Waits for an answer',
  done: 'Closed for the app',
  gone: 'It is not there any more',
};

/** The same question in Jira or ServiceNow. An answer there comes back here. */
function TicketCard(props: {
  ticket: Schemas['TicketView'];
  gateId: string;
  onLooked: (gate: Gate) => void;
}) {
  const { ticket, gateId, onLooked } = props;
  const [busy, setBusy] = useState(false);
  const [failed, setFailed] = useState(false);
  const isGone = ticket.step === 'gone';

  async function look() {
    setBusy(true);
    setFailed(false);
    try {
      const params = { path: { gate_id: gateId } };
      await unwrap(engine.POST('/api/v1/registry/gates/{gate_id}/ticket', { params }));
      // The app looks in the background, which takes about a second.
      await new Promise((done) => setTimeout(done, LOOK_MS));
      onLooked(await load(gateId));
    } catch {
      setFailed(true);
    } finally {
      setBusy(false);
    }
  }

  return (
    <Card
      title={`Ticket in ${ticket.tool}`}
      actions={
        ticket.step !== 'done' && (
          <Button busy={busy} onClick={look}>
            {isGone ? 'Make a new ticket' : 'Look now'}
          </Button>
        )
      }
    >
      {ticket.problem && (
        <Notice tone="warn" title={ticket.problem}>
          You can decide here. The ticket is brought up to date later.
        </Notice>
      )}
      {failed && <Notice tone="bad" title="The app could not look at the ticket. Try again." />}
      {ticket.note && <Notice tone="info">{ticket.note}</Notice>}
      <KeyValueList
        items={[
          {
            label: 'Ticket',
            value: ticket.url ? (
              <a href={ticket.url} target="_blank" rel="noreferrer">
                {ticket.key}
              </a>
            ) : (
              'None yet'
            ),
          },
          {
            label: 'State',
            value: `${STEP_WORDS[ticket.step]}${ticket.status ? ` (${ticket.tool}: ${ticket.status})` : ''}`,
          },
          ...(ticket.read_at
            ? [{ label: 'Last look', value: formatDateTime(ticket.read_at) }]
            : []),
        ]}
      />
    </Card>
  );
}

/** Who built it, who asked, and who said yes until now. */
function People({ gate }: { gate: Gate }) {
  const { made_by, approvals } = gate;
  if (!made_by.length && !approvals.length && gate.approvals_needed === 1) return null;
  const good = approvals.filter((it) => !it.is_outdated).length;
  return (
    <Card title="Who built it, and who approves it">
      <KeyValueList
        items={[
          ...made_by.map((it) => ({ label: it.name, value: sentence(it.did) })),
          ...approvals.map((it) => ({
            label: `Approved by ${nameOf(it)}`,
            value: `${formatDateTime(it.at)}. ${it.reason}${it.is_outdated ? ' Something changed since then, so it does not count any more.' : ''}`,
          })),
          ...(gate.approvals_needed > 1 && gate.state === 'open'
            ? [{ label: 'Approvals', value: `${good} of ${gate.approvals_needed}` }]
            : []),
        ]}
      />
    </Card>
  );
}

/** ["trained it", "changed its tests"] becomes "Trained it and changed its tests." */
function sentence(did: readonly string[]): string {
  const text = new Intl.ListFormat('en').format(did);
  return `${text.charAt(0).toUpperCase()}${text.slice(1)}.`;
}

type Choice = 'approve' | 'override' | 'refuse';

function Answer(props: {
  gate: Gate;
  onDecided: (gate: Gate) => void;
  onOutOfDate: () => Promise<void>;
}) {
  const { gate, onDecided, onOutOfDate } = props;
  const hasProblems = gate.problems.length > 0;
  const latest = localDate(gate.override_ends_before, -1);
  const form = useForm({
    initial: { choice: '' as Choice | '', reason: '', approver: '', ends: '' },
    validate: ({ choice, reason, approver, ends }) => ({
      choice: choice ? null : 'Choose one.',
      reason: reason.trim() ? null : 'Write a reason.',
      approver: choice === 'override' && !approver.trim() ? 'Write the name.' : null,
      ends: choice === 'override' && !ends ? 'Choose the last day.' : null,
    }),
    onSubmit: async ({ choice, reason, approver, ends }) => {
      try {
        onDecided(
          await unwrap(
            engine.POST('/api/v1/registry/gates/{gate_id}/decision', {
              params: { path: { gate_id: gate.id } },
              body: {
                seen: gate.seen,
                approve: choice !== 'refuse',
                reason: reason.trim(),
                ...(choice === 'override'
                  ? {
                      override: {
                        approver_name: approver.trim(),
                        ends_at: endOfDay(ends),
                      },
                    }
                  : {}),
              },
            }),
          ),
        );
      } catch (error) {
        const code = isProblem(error)
          ? error.code
          : (error as { problem?: { code?: string } }).problem?.code;
        if (code !== 'registry.gate_changed') throw error;
        await onOutOfDate();
      }
    },
  });
  const { choice } = form.values;
  const approval = hasProblems
    ? {
        value: 'override' as const,
        label: 'Allow it for a limited time, in spite of the problems',
        hint: 'A named person answers for it. After the last day it has no effect any more.',
      }
    : { value: 'approve' as const, label: 'Approve' };
  return (
    <Card title="Your decision">
      <Form
        form={form}
        submitLabel={SUBMIT[choice || (gate.cannot_approve ? 'refuse' : 'approve')]}
      >
        {!gate.is_team && (
          <p>
            You are the only person here, so you decide about your own work. The record says so.
          </p>
        )}
        {gate.cannot_approve && (
          <Notice tone="info" title="You cannot approve this">
            {gate.cannot_approve}
          </Notice>
        )}
        <RadioField<Choice>
          label="Decision"
          options={[
            ...(gate.cannot_approve ? [] : [approval]),
            { value: 'refuse', label: 'Refuse' },
          ]}
          {...form.field('choice')}
        />
        <TextAreaField
          label="Reason"
          hint="One or two sentences. They stay in the record and in the activity log."
          maxLength={2000}
          {...form.field('reason')}
        />
        {choice === 'override' && (
          <>
            <TextField
              label="Who answers for it"
              hint="The full name of the person."
              maxLength={200}
              {...form.field('approver')}
            />
            <TextField
              label="Last day"
              hint="At most 90 days from today."
              type="date"
              min={localDate(new Date().toISOString())}
              max={latest}
              {...form.field('ends')}
            />
          </>
        )}
      </Form>
    </Card>
  );
}

const SUBMIT: Record<Choice, string> = {
  approve: 'Save the decision',
  override: 'Allow it until this day',
  refuse: 'Refuse',
};
