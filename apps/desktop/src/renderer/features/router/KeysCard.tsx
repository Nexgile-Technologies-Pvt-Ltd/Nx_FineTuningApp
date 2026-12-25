/** The keys of one agent: make, change, replace and take back, and what came with each. */
import { unwrap } from '@nexgile/api-client';
import {
  Button,
  Card,
  CodeView,
  ConfirmDialog,
  DataTable,
  Dialog,
  EmptyState,
  Form,
  formatDateTime,
  KeyValueList,
  Load,
  Notice,
  NumberField,
  plural,
  SelectField,
  StatusLabel,
  TextField,
  useForm,
  useRequest,
} from '@nexgile/ui';
import { useState } from 'react';
import { engine } from '../../app/engine';
import {
  costWords,
  type Issued,
  type Key,
  type KeyUse,
  keyState,
  limitProblem,
  limitWords,
  OVERLAPS,
  toLimit,
  USE_DAYS,
} from './keys';
import { ManyField } from './ManyField';
import type { Agent } from './words';

type Task = 'open' | 'change' | 'replace' | 'revoke';

export function KeysCard({ agent, onChanged }: { agent: Agent; onChanged: () => void }) {
  const [issued, setIssued] = useState<Issued | null>(null);
  const [making, setMaking] = useState(false);
  const [chosen, setChosen] = useState<{ id: string; task: Task } | null>(null);
  const agentId = agent.agent.id;
  const use = useRequest(
    (signal) => {
      const params = { path: { agent_id: agentId }, query: { days: USE_DAYS } };
      return unwrap(engine.GET('/api/v1/router/agents/{agent_id}/key-use', { params, signal }));
    },
    [agentId],
  );
  const numbersOf = (key: Key) =>
    use.status === 'ready' ? (use.data.find((one) => one.key_id === key.id) ?? null) : undefined;
  const key = agent.keys.find((one) => one.id === chosen?.id);
  const task = key ? chosen?.task : undefined;
  const close = () => setChosen(null);

  function done(next?: Issued) {
    if (next) setIssued(next);
    setMaking(false);
    close();
    onChanged();
  }

  return (
    <Card
      title="Keys"
      actions={
        <Button icon="add" onClick={() => setMaking(true)}>
          Make a key
        </Button>
      }
    >
      <div className="nx-stack">
        {issued && <NewKey issued={issued} keys={agent.keys} onStored={() => setIssued(null)} />}
        <DataTable
          label={`Keys of ${agent.agent.name}`}
          layout="fit"
          rows={agent.keys}
          rowId={(row) => row.id}
          onOpenRow={(row) => setChosen({ id: row.id, task: 'open' })}
          whenEmpty={<EmptyState title="No key yet">Without a key, nobody can ask.</EmptyState>}
          columns={[
            { id: 'ending', header: 'Key', cell: (row) => <code>…{row.ending}</code>, minWidth: 5 },
            { id: 'state', header: 'State', cell: (row) => <State value={row} />, grow: 2 },
            {
              id: 'requests',
              header: `Requests in ${USE_DAYS} days`,
              cell: (row) => <Requests use={numbersOf(row)} />,
              grow: 2,
            },
            {
              id: 'last',
              header: 'Last request',
              cell: (row) => (row.last_used_at ? formatDateTime(row.last_used_at) : 'None yet'),
              grow: 2,
            },
          ]}
        />
        {use.status === 'error' && (
          <Notice tone="warn" title="The app cannot say now what came with each key.">
            <Button onClick={use.reload}>Try again</Button>
          </Notice>
        )}
      </div>
      <Dialog open={making} title="Make a key" onClose={() => setMaking(false)}>
        <KeyForm agentId={agentId} onCancel={() => setMaking(false)} onDone={done} />
      </Dialog>
      {key && (
        <>
          <Dialog open={task === 'open'} title={`Key …${key.ending}`} onClose={close}>
            <KeyDetails
              value={key}
              keys={agent.keys}
              use={numbersOf(key)}
              onTask={(next) => setChosen({ id: key.id, task: next })}
            />
          </Dialog>
          <Dialog open={task === 'change'} title={`Change the key …${key.ending}`} onClose={close}>
            <KeyForm agentId={agentId} value={key} onCancel={close} onDone={done} />
          </Dialog>
          <Dialog
            open={task === 'replace'}
            title={`Replace the key …${key.ending}`}
            onClose={close}
          >
            <ReplaceForm value={key} onCancel={close} onDone={done} />
          </Dialog>
          <ConfirmDialog
            open={task === 'revoke'}
            title={`Take back the key that ends in “${key.ending}”?`}
            confirmLabel="Take back the key"
            danger
            onClose={close}
            onConfirm={async () => {
              const params = { path: { key_id: key.id } };
              await unwrap(engine.DELETE('/api/v1/router/keys/{key_id}', { params }));
              done();
            }}
          >
            Programs that use it get an error from their next request on.
          </ConfirmDialog>
        </>
      )}
    </Card>
  );
}

function NewKey(props: { issued: Issued; keys: readonly Key[]; onStored: () => void }) {
  const { issued, keys, onStored } = props;
  // The list has the newest state, so the end of an old key is right there.
  const old = keys.filter(
    (one) =>
      one.id !== issued.info.id &&
      issued.info.replaces !== null &&
      (one.id === issued.info.replaces || one.replaces === issued.info.replaces) &&
      keyState(one).works,
  );
  return (
    <Notice tone="warn" title="Copy this key now. The app does not keep it.">
      <CodeView label="New key" text={issued.key} />
      {old.map((one) => (
        <p key={one.id}>
          The key …{one.ending} still works until {formatDateTime(one.expires_at)}. Give your
          program the new key before that.
        </p>
      ))}
      <Button onClick={onStored}>I have stored it</Button>
    </Notice>
  );
}

function State({ value }: { value: Key }) {
  const { tone, words, works } = keyState(value);
  return (
    <>
      <StatusLabel tone={tone}>{words}</StatusLabel>
      {works && value.expires_at && ` until ${formatDateTime(value.expires_at)}`}
    </>
  );
}

/** `undefined`: the numbers are not there yet. `null`: no request came. */
function Requests({ use }: { use: KeyUse | null | undefined }) {
  if (use === undefined) return '…';
  if (use === null) return '0';
  const refused = use.refused > 0 ? `, ${plural(use.refused, 'refused', 'refused')}` : '';
  return `${plural(use.requests, 'request', 'requests')}${refused}`;
}

function KeyDetails(props: {
  value: Key;
  keys: readonly Key[];
  use: KeyUse | null | undefined;
  onTask: (task: Task) => void;
}) {
  const { value: key, keys, use, onTask } = props;
  const { works } = keyState(key);
  const ended = works ? null : 'This key does not work any more. Make a new one.';
  const first = keys.find((one) => one.id === key.replaces);
  return (
    <div className="nx-stack">
      <KeyValueList
        items={[
          { label: 'State', value: <State value={key} /> },
          { label: 'For', value: key.tasks?.join(', ') ?? 'Every task' },
          { label: 'Limits', value: limitWords(key) },
          ...(first
            ? [{ label: 'Shares its limits with', value: <code>…{first.ending}</code> }]
            : []),
          { label: 'Made on', value: formatDateTime(key.created_at) },
          {
            label: 'Last request',
            value: key.last_used_at ? formatDateTime(key.last_used_at) : 'None yet',
          },
        ]}
      />
      <h3>In the last {USE_DAYS} days</h3>
      {use === undefined && <p>These numbers are not there yet.</p>}
      {use === null && <p>No request came with this key.</p>}
      {use && (
        <KeyValueList
          items={[
            { label: 'Requests', value: plural(use.requests, 'request', 'requests') },
            {
              label: 'Refused by a limit or a rule',
              value: plural(use.refused, 'request', 'requests'),
            },
            { label: 'Failed', value: plural(use.failed, 'request', 'requests') },
            {
              label: 'Tokens',
              value: `${plural(use.input_tokens, 'token', 'tokens')} in, ${plural(use.output_tokens, 'token', 'tokens')} out`,
            },
            { label: 'Cost', value: costWords(use) },
          ]}
        />
      )}
      <div className="nx-row">
        <Button blockedReason={ended} onClick={() => onTask('change')}>
          Change tasks, end and limits
        </Button>
        <Button blockedReason={ended} onClick={() => onTask('replace')}>
          Replace
        </Button>
        <Button variant="danger" blockedReason={ended} onClick={() => onTask('revoke')}>
          Take back
        </Button>
      </div>
    </div>
  );
}

/** The last day in the clock of this computer, as a date field has it. */
function dayOf(iso: string | null): string {
  if (iso === null) return '';
  const at = new Date(iso);
  const two = (number: number) => String(number).padStart(2, '0');
  return `${at.getFullYear()}-${two(at.getMonth() + 1)}-${two(at.getDate())}`;
}

const endOf = (day: string) => (day ? new Date(`${day}T23:59:59`).toISOString() : null);

export function KeyForm(props: {
  agentId: string;
  /** Left out for a new key. */
  value?: Key;
  onDone: (issued?: Issued) => void;
  onCancel: () => void;
}) {
  const { agentId, value: key, onDone, onCancel } = props;
  const policy = useRequest(
    (signal) => unwrap(engine.GET('/api/v1/router/policy', { signal })),
    [],
  );
  const form = useForm({
    initial: {
      tasks: [...(key?.tasks ?? [])],
      last_day: dayOf(key?.expires_at ?? null),
      requests: String(key?.requests_per_minute ?? ''),
      tokens: String(key?.tokens_per_minute ?? ''),
      expensive: String(key?.expensive_per_hour ?? ''),
    },
    validate: ({ requests, tokens, expensive }) => ({
      requests: limitProblem(requests),
      tokens: limitProblem(tokens),
      expensive: limitProblem(expensive),
    }),
    onSubmit: async ({ tasks, last_day, requests, tokens, expensive }) => {
      const sameDay = key && last_day === dayOf(key.expires_at);
      const body = {
        tasks: tasks.length > 0 ? tasks : null,
        // The hour of the end stays when nobody touched the day.
        expires_at: sameDay ? key.expires_at : endOf(last_day),
        requests_per_minute: toLimit(requests),
        tokens_per_minute: toLimit(tokens),
        expensive_per_hour: toLimit(expensive),
      };
      if (key) {
        const params = { path: { key_id: key.id } };
        await unwrap(engine.PUT('/api/v1/router/keys/{key_id}', { params, body }));
        onDone();
      } else {
        const params = { path: { agent_id: agentId } };
        onDone(
          await unwrap(engine.POST('/api/v1/router/agents/{agent_id}/keys', { params, body })),
        );
      }
    },
  });
  return (
    <Load state={policy} loadingLabel="Loading the tasks">
      {({ active }) => {
        const known = active.version.policy?.tasks ?? [];
        return (
          <Form form={form} submitLabel={key ? 'Save' : 'Make the key'} onCancel={onCancel}>
            {(known.length > 0 || form.values.tasks.length > 0) && (
              <ManyField
                label="Only for these tasks"
                hint="None chosen: every task. With one task, each request counts as this task, whatever the agent says."
                options={known.map(({ name }) => ({ value: name, label: name }))}
                value={form.values.tasks}
                onChange={(tasks) => form.set('tasks', tasks)}
              />
            )}
            <NumberField
              label="Most requests in a minute"
              hint="Above it, the agent gets the usual answer 429 with the time to wait."
              optional
              {...form.field('requests')}
            />
            <NumberField
              label="Most tokens in a minute"
              hint="Text in and out together."
              optional
              {...form.field('tokens')}
            />
            <NumberField
              label="Most requests to expensive models in an hour"
              hint="These are all frontier models, and the models for hard cases. Above it, a cheaper model answers, if one may do the task."
              optional
              {...form.field('expensive')}
            />
            <TextField label="Last day" type="date" optional {...form.field('last_day')} />
          </Form>
        );
      }}
    </Load>
  );
}

function ReplaceForm(props: {
  value: Key;
  onDone: (issued: Issued) => void;
  onCancel: () => void;
}) {
  const { value: key, onDone, onCancel } = props;
  const form = useForm({
    initial: { overlap: '24', last_day: '' },
    onSubmit: async ({ overlap, last_day }) => {
      const params = { path: { key_id: key.id } };
      const body = { overlap_hours: Number(overlap), expires_at: endOf(last_day) };
      onDone(await unwrap(engine.POST('/api/v1/router/keys/{key_id}/replace', { params, body })));
    },
  });
  return (
    <Form form={form} submitLabel="Make the new key" onCancel={onCancel}>
      <p>
        The new key gets the same tasks and limits. While both keys work, they share the limits.
      </p>
      <SelectField
        label="The old key goes on working"
        hint="So your programs can change over one after the other."
        options={OVERLAPS}
        {...form.field('overlap')}
      />
      <TextField label="Last day of the new key" type="date" optional {...form.field('last_day')} />
    </Form>
  );
}
