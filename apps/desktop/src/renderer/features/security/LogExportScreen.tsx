/** The activity log goes to the SIEM of the company (ADM-9), and alerts go to a chat. */
import { type Schemas, unwrap } from '@nexgile/api-client';
import {
  Button,
  Card,
  CheckboxField,
  type Column,
  ConfirmDialog,
  DataTable,
  Dialog,
  EmptyState,
  ErrorState,
  Form,
  formatDateTime,
  formatNumber,
  Load,
  Notice,
  NumberField,
  type Problem,
  parseNumber,
  SelectField,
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

type Target = Schemas['LogTargetView'];
type Targets = Schemas['LogTargets'];
type Kind = Target['kind'];
type Place = NonNullable<Schemas['AlertsView']['place']>;

const KINDS: Record<Kind, { title: string; example: string; hint: string }> = {
  splunk: {
    title: 'Splunk',
    example: 'https://splunk.example.com:8088',
    hint: 'The address of the HTTP Event Collector.',
  },
  syslog: {
    title: 'Syslog with CEF, for Sentinel, QRadar and others',
    example: 'tls://siem.example.com:6514',
    hint: 'A receiver that reads the length in front of each message (RFC 5425). Without TLS it begins with tcp:// and has to be inside your network.',
  },
  web: {
    title: 'JSON over HTTPS, for other services',
    example: 'https://siem.example.com/events',
    hint: 'It gets a list of events in the format OCSF.',
  },
};

const needed = (text: string, words: string) => (text.trim() ? null : words);

export function LogExportScreen() {
  return (
    <SecurityFrame active="/security/log-export" me={useMe()}>
      <TargetsCard />
      <AlertsCard />
    </SecurityFrame>
  );
}

// -- the activity log ------------------------------------------------------------------------------- //

function TargetsCard() {
  const targets = useRequest(
    (signal) => unwrap(engine.GET('/api/v1/security/log-targets', { signal })),
    [],
  );
  const [adding, setAdding] = useState(false);
  const saved = () => {
    setAdding(false);
    targets.reload();
  };
  return (
    <Card
      title="Where the activity log goes"
      actions={
        <Button icon="add" onClick={() => setAdding(true)}>
          Add a SIEM
        </Button>
      }
    >
      <Load state={targets} loadingLabel="Loading where the log goes">
        {(found) => <TargetList found={found} onChanged={targets.reload} />}
      </Load>
      <Dialog open={adding} size="large" title="Add a SIEM" onClose={() => setAdding(false)}>
        <TargetForm onSaved={saved} onCancel={() => setAdding(false)} />
      </Dialog>
    </Card>
  );
}

function stateOf(target: Target) {
  if (!target.is_on) return <StatusLabel tone="quiet">Paused</StatusLabel>;
  if (target.failing_since) return <StatusLabel tone="bad">Nothing arrives</StatusLabel>;
  return <StatusLabel tone="good">Works</StatusLabel>;
}

function TargetList({ found, onChanged }: { found: Targets; onChanged: () => void }) {
  const [changing, setChanging] = useState<Target | null>(null);
  const [removing, setRemoving] = useState<Target | null>(null);
  const columns: Array<Column<Target>> = [
    { id: 'name', header: 'Name', cell: (row) => row.name, minWidth: 9, grow: 1 },
    { id: 'address', header: 'Address', cell: (row) => row.url, minWidth: 14, grow: 2 },
    { id: 'state', header: 'State', cell: stateOf, minWidth: 9 },
    {
      id: 'sent',
      header: 'Last arrived',
      cell: (row) => (row.last_sent_at ? formatDateTime(row.last_sent_at) : 'Never'),
      minWidth: 9,
    },
    {
      id: 'waiting',
      header: 'Waiting',
      cell: (row) => formatNumber(row.waiting_entries),
      align: 'end',
      minWidth: 5,
    },
    {
      id: 'change',
      header: 'Change',
      cell: (row) => (
        <div className="nx-row">
          <Button size="small" aria-label={`Change ${row.name}`} onClick={() => setChanging(row)}>
            Change
          </Button>
          <Button size="small" aria-label={`Remove ${row.name}`} onClick={() => setRemoving(row)}>
            Remove
          </Button>
        </div>
      ),
      minWidth: 12,
    },
  ];
  return (
    <div className="nx-stack">
      <p>
        Every entry goes out in order, and stays here too. While a SIEM is down, its entries wait in
        the activity log. After a break some can arrive twice. Each has a number, so the SIEM can
        tell.
      </p>
      {found.targets
        .filter((one) => one.is_on && one.failing_since)
        .map((one) => (
          <Failing key={one.id} target={one} limit={found.limit_mb} onTried={onChanged} />
        ))}
      <DataTable
        label="Where the activity log goes"
        layout="fit"
        rows={found.targets}
        rowId={(row) => row.id}
        columns={columns}
        whenEmpty={
          <EmptyState title="The log stays in this app">
            Add the SIEM of your company, and it gets each entry a few seconds after it is written.
          </EmptyState>
        }
      />
      {found.targets.length > 0 && <Limit limit={found.limit_mb} onSaved={onChanged} />}
      {found.targets.some((one) => one.short_names) && <ShortForm />}
      <Dialog
        open={changing !== null}
        size="large"
        title={`Change “${changing?.name ?? ''}”`}
        onClose={() => setChanging(null)}
      >
        {changing && (
          <TargetForm
            target={changing}
            onCancel={() => setChanging(null)}
            onSaved={() => {
              setChanging(null);
              onChanged();
            }}
          />
        )}
      </Dialog>
      <ConfirmDialog
        open={removing !== null}
        title={`Send nothing more to “${removing?.name ?? ''}”?`}
        confirmLabel="Remove"
        onClose={() => setRemoving(null)}
        onConfirm={async () => {
          if (!removing) return;
          const params = { path: { target_id: removing.id } };
          await unwrap(engine.DELETE('/api/v1/security/log-targets/{target_id}', { params }));
          setRemoving(null);
          onChanged();
        }}
      >
        What has arrived there stays there. The app forgets the token and where it stopped. To go on
        later without a gap, choose “Change” and pause it.
      </ConfirmDialog>
    </div>
  );
}

function Failing(props: { target: Target; limit: number; onTried: () => void }) {
  const { target, limit, onTried } = props;
  const [busy, setBusy] = useState(false);
  const [problem, setProblem] = useState<Problem | null>(null);
  async function tryNow() {
    setBusy(true);
    setProblem(null);
    try {
      const params = { path: { target_id: target.id } };
      await unwrap(engine.POST('/api/v1/security/log-targets/{target_id}/try', { params }));
      onTried();
    } catch (error) {
      setProblem(toProblem(error));
    } finally {
      setBusy(false);
    }
  }
  return (
    <Notice tone="bad" title={`Nothing arrives at “${target.name}”. ${target.problem ?? ''}`}>
      <div className="nx-stack">
        <p>
          {target.failing_since && `Since ${formatDateTime(target.failing_since)}. `}
          {formatNumber(target.waiting_entries)} entries wait, about{' '}
          {formatNumber(target.waiting_mb)} MB of at most {formatNumber(limit)} MB.{' '}
          {target.next_step}
        </p>
        {problem && <ErrorState problem={problem} compact />}
        <div className="nx-row">
          <Button size="small" busy={busy} onClick={() => void tryNow()}>
            Try now
          </Button>
        </div>
      </div>
    </Notice>
  );
}

interface TargetFormProps {
  target?: Target;
  onSaved: () => void;
  onCancel: () => void;
}

function TargetForm({ target, onSaved, onCancel }: TargetFormProps) {
  const form = useForm({
    initial: {
      kind: target?.kind ?? ('splunk' as Kind),
      name: target?.name ?? '',
      url: target?.url ?? '',
      internal: target?.internal ?? false,
      header: target?.header ?? 'Authorization',
      token: '',
      short_names: target?.short_names ?? false,
      from_start: false,
      is_on: target?.is_on ?? true,
    },
    validate: (values) => ({
      name: needed(values.name, 'Enter a name.'),
      url: needed(values.url, 'Enter the address.'),
      header: values.kind === 'web' ? needed(values.header, 'Enter the name of the header.') : null,
      token:
        values.kind === 'splunk' && !target
          ? needed(values.token, 'Enter the token of the HTTP Event Collector.')
          : null,
    }),
    onSubmit: async (values) => {
      const settings = {
        name: values.name.trim(),
        url: values.url.trim(),
        internal: values.internal,
        header: values.header.trim(),
        short_names: values.short_names,
        token: values.token || null,
      };
      if (target) {
        const params = { path: { target_id: target.id } };
        const body = { ...settings, is_on: values.is_on };
        await unwrap(engine.PUT('/api/v1/security/log-targets/{target_id}', { params, body }));
      } else {
        const body = { ...settings, kind: values.kind, from_start: values.from_start };
        await unwrap(engine.POST('/api/v1/security/log-targets', { body }));
      }
      onSaved();
    },
  });
  const { kind } = form.values;
  return (
    <Form
      form={form}
      submitLabel={target ? 'Save' : 'Send a first entry and add it'}
      onCancel={onCancel}
    >
      {!target && (
        <SelectField
          label="Way"
          options={Object.entries(KINDS).map(([value, { title }]) => ({
            value: value as Kind,
            label: title,
          }))}
          {...form.field('kind')}
        />
      )}
      <TextField label="Name" hint="For this app only." {...form.field('name')} />
      <TextField
        label="Address"
        placeholder={KINDS[kind].example}
        hint={KINDS[kind].hint}
        {...form.field('url')}
      />
      <CheckboxField label="It is inside your network" {...form.check('internal')} />
      {kind === 'web' && (
        <TextField
          label="Header for the token"
          hint="Many services use “Authorization”, and others a name such as “X-Api-Key”."
          {...form.field('header')}
        />
      )}
      {kind !== 'syslog' && (
        <TextField
          label={target ? 'New token' : 'Token'}
          type="password"
          autoComplete="off"
          optional={kind === 'web' || target !== undefined}
          hint={
            target
              ? 'Leave it empty to keep the one from before.'
              : kind === 'web'
                ? 'The whole value of the header, for example “Bearer 1234”.'
                : 'No screen shows it again.'
          }
          {...form.field('token')}
        />
      )}
      <CheckboxField
        label="Send short forms in place of names"
        hint="The same name always has the same short form. You can look up the short form of a person on this page."
        {...form.check('short_names')}
      />
      {target ? (
        <CheckboxField
          label="Send entries"
          hint="While this is off they wait, and go out when you switch it on again."
          {...form.check('is_on')}
        />
      ) : (
        <CheckboxField
          label="Also send everything that is in the log already"
          {...form.check('from_start')}
        />
      )}
    </Form>
  );
}

function Limit({ limit, onSaved }: { limit: number; onSaved: () => void }) {
  const form = useForm({
    initial: { limit: String(limit) },
    validate: (values) => {
      const size = parseNumber(values.limit);
      return {
        limit:
          size !== null && Number.isInteger(size) && size >= 10 && size <= 1_000_000
            ? null
            : 'Enter a whole number from 10 to 1,000,000.',
      };
    },
    onSubmit: async (values) => {
      const body = { limit_mb: parseNumber(values.limit) ?? limit };
      await unwrap(engine.PUT('/api/v1/security/log-targets/limit', { body }));
      onSaved();
    },
  });
  return (
    <Form form={form} submitLabel="Save the limit">
      <NumberField
        label="How much may wait for a SIEM"
        unit="MB"
        hint="You get an alert at 80 percent. At the limit, the clean-up of old entries does not wait for the SIEM any more."
        {...form.field('limit')}
      />
    </Form>
  );
}

function ShortForm() {
  const [found, setFound] = useState<{ name: string; short: string } | null>(null);
  const form = useForm({
    initial: { name: '' },
    validate: ({ name }) => ({ name: needed(name, 'Enter a name.') }),
    onSubmit: async ({ name }) => {
      const answer = await unwrap(
        engine.POST('/api/v1/security/log-targets/short-form', { body: { name: name.trim() } }),
      );
      setFound({ name: name.trim(), short: answer.short_form });
    },
  });
  return (
    <div className="nx-stack">
      <Form form={form} submitLabel="Show the short form">
        <TextField
          label="Whose short form do you need?"
          hint="As the name is in the activity log."
          {...form.field('name')}
        />
      </Form>
      {found && (
        <p role="status">
          The SIEM shows {found.name} as <code>{found.short}</code>.
        </p>
      )}
    </div>
  );
}

// -- alerts -------------------------------------------------------------------------------------------- //

function AlertsCard() {
  const alerts = useRequest(
    (signal) => unwrap(engine.GET('/api/v1/security/alerts', { signal })),
    [],
  );
  const [entering, setEntering] = useState(false);
  const [removing, setRemoving] = useState(false);
  return (
    <Card title="Alerts">
      <Load state={alerts} loadingLabel="Loading the address for alerts">
        {(found) => (
          <div className="nx-stack">
            <p>
              An alert goes out when somebody uses emergency access or ends a legal hold, and before
              too much of the activity log waits for a SIEM.
            </p>
            {found.not_arrived > 0 && (
              <Notice tone="warn" title="Not every alert of the last day has arrived.">
                {formatNumber(found.not_arrived)} did not go out so far.{' '}
                {found.place
                  ? 'The app keeps trying for a day. Check the address.'
                  : 'Enter an address, so that the next one does.'}
              </Notice>
            )}
            <p>{found.place ? `They go to ${where(found.place)}.` : 'They stay in this app.'}</p>
            <div className="nx-row">
              <Button onClick={() => setEntering(true)}>
                {found.place ? 'Enter another address' : 'Enter an address'}
              </Button>
              {found.place && <Button onClick={() => setRemoving(true)}>Remove the address</Button>}
            </div>
          </div>
        )}
      </Load>
      <Dialog open={entering} title="Where alerts go" onClose={() => setEntering(false)}>
        <AlertForm
          onCancel={() => setEntering(false)}
          onSaved={() => {
            setEntering(false);
            alerts.reload();
          }}
        />
      </Dialog>
      <ConfirmDialog
        open={removing}
        title="Send no more alerts?"
        confirmLabel="Remove the address"
        onClose={() => setRemoving(false)}
        onConfirm={async () => {
          await unwrap(engine.DELETE('/api/v1/security/alerts/address'));
          setRemoving(false);
          alerts.reload();
        }}
      >
        Alerts are then only in the activity log and on the page “Health”.
      </ConfirmDialog>
    </Card>
  );
}

const where = (place: Place) => (place.port === 443 ? place.host : `${place.host}:${place.port}`);

function AlertForm({ onSaved, onCancel }: { onSaved: () => void; onCancel: () => void }) {
  const form = useForm({
    initial: { url: '', internal: false },
    validate: ({ url }) => ({ url: needed(url, 'Enter the address.') }),
    onSubmit: async (values) => {
      const body = { url: values.url.trim(), internal: values.internal };
      await unwrap(engine.PUT('/api/v1/security/alerts/address', { body }));
      onSaved();
    },
  });
  return (
    <Form form={form} submitLabel="Send a first message and save" onCancel={onCancel}>
      <TextField
        label="Web address for messages"
        type="password"
        autoComplete="off"
        hint="Your chat makes it. Slack calls it an incoming webhook. Whoever has it can write there, so no screen shows it again."
        {...form.field('url')}
      />
      <CheckboxField label="It is inside your network" {...form.check('internal')} />
    </Form>
  );
}
