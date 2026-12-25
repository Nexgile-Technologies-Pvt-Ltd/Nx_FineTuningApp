/** Turns the API on and off, and makes and takes back keys (INT-1). */
import { type Schemas, unwrap } from '@nexgile/api-client';
import {
  Button,
  Card,
  CodeView,
  ConfirmDialog,
  DataTable,
  Dialog,
  EmptyState,
  EndsSoon,
  ErrorState,
  Form,
  formatDateTime,
  KeyValueList,
  Load,
  Notice,
  NumberField,
  type Problem,
  parseNumber,
  RadioField,
  StatusLabel,
  type Tone,
  TextField,
  toProblem,
  useForm,
  useRequest,
} from '@nexgile/ui';
import { useEffect, useRef, useState } from 'react';
import { engine } from '../../app/engine';
import { ApiFrame } from './ApiFrame';

type Access = Schemas['Access'];
type Key = Schemas['ApiKey'];
type NewKey = Schemas['NewApiKey'];

const STATES: Record<Access['state'], { tone: Tone; words: string }> = {
  off: { tone: 'quiet', words: 'Off' },
  starting: { tone: 'info', words: 'Starting' },
  running: { tone: 'good', words: 'On' },
  port_taken: { tone: 'bad', words: 'On, but the port is taken' },
};
/** (proposed) A week is enough to give a script a new key. */
const WARN_MINUTES = 7 * 24 * 60;
const FIRST_DAYS = 90;
const LONGEST_DAYS = 366;
const USERS = [
  {
    value: 'script' as const,
    label: 'A script of mine',
    hint: 'It can do on this computer what you can do in the app.',
  },
  {
    value: 'agent' as const,
    label: 'A coding agent',
    hint: 'It can never approve anything, and asks you before it spends money or deletes something.',
  },
];

export function AccessScreen() {
  const access = useRequest((signal) => unwrap(engine.GET('/api/v1/api/access', { signal })), []);
  const keys = useRequest((signal) => unwrap(engine.GET('/api/v1/api/keys', { signal })), []);
  return (
    <ApiFrame active="/api">
      <Load state={access} loadingLabel="Looking whether the API is on">
        {(now) => (
          <AccessCard
            access={now}
            onChanged={() => {
              access.reload();
              keys.reload();
            }}
          />
        )}
      </Load>
      <Load state={keys} loadingLabel="Loading the keys">
        {(list) => (
          <KeysCard
            keys={list}
            isOff={access.status === 'ready' && !access.data.on}
            onChanged={keys.reload}
          />
        )}
      </Load>
    </ApiFrame>
  );
}

function AccessCard({ access, onChanged }: { access: Access; onChanged: () => void }) {
  const [changing, setChanging] = useState(false);
  const [busy, setBusy] = useState(false);
  const [problem, setProblem] = useState<Problem | null>(null);
  const state = STATES[access.state];
  // While something else has the port, the app tries again by itself. Show it as soon as it works.
  const latest = useRef(onChanged);
  latest.current = onChanged;
  const isWaiting = access.on && access.state !== 'running';
  useEffect(() => {
    if (!isWaiting) return undefined;
    const timer = setInterval(() => latest.current(), 2000);
    return () => clearInterval(timer);
  }, [isWaiting]);

  async function turn() {
    setBusy(true);
    setProblem(null);
    try {
      const body = { on: !access.on, port: access.port };
      await unwrap(engine.PUT('/api/v1/api/access', { body }));
      onChanged();
    } catch (error) {
      setProblem(toProblem(error));
    } finally {
      setBusy(false);
    }
  }

  return (
    <Card
      title="Access"
      actions={
        <>
          <Button onClick={() => setChanging(true)}>Change the port</Button>
          <Button variant={access.on ? 'secondary' : 'primary'} busy={busy} onClick={turn}>
            {access.on ? 'Turn off' : 'Turn on'}
          </Button>
        </>
      }
    >
      <div className="nx-stack">
        {problem && <ErrorState problem={problem} compact />}
        {access.next_step && (
          <Notice tone="bad" title={access.reason}>
            {access.next_step}
          </Notice>
        )}
        <KeyValueList
          items={[
            { label: 'State', value: <StatusLabel tone={state.tone}>{state.words}</StatusLabel> },
            { label: 'Address', value: <code>{access.address}</code> },
            {
              label: 'Who can call it',
              value: access.on
                ? 'Programs on this computer that have a key. Other computers and web pages cannot.'
                : 'Nobody',
            },
          ]}
        />
      </div>
      <Dialog open={changing} title="Change the port" onClose={() => setChanging(false)}>
        <PortForm
          access={access}
          onCancel={() => setChanging(false)}
          onSaved={() => {
            setChanging(false);
            onChanged();
          }}
        />
      </Dialog>
    </Card>
  );
}

function PortForm(props: { access: Access; onSaved: () => void; onCancel: () => void }) {
  const form = useForm({
    initial: { port: String(props.access.port) },
    validate: ({ port }) => {
      const wanted = parseNumber(port);
      const right = wanted !== null && Number.isInteger(wanted) && wanted >= 1024;
      return { port: right && wanted <= 65535 ? null : 'Enter a number from 1024 to 65535.' };
    },
    onSubmit: async ({ port }) => {
      const body = { on: props.access.on, port: parseNumber(port) ?? 0 };
      await unwrap(engine.PUT('/api/v1/api/access', { body }));
      props.onSaved();
    },
  });
  return (
    <Form form={form} submitLabel="Save" onCancel={props.onCancel}>
      <NumberField
        label="Port"
        hint="Change it only when another program needs this one. Your scripts then need the new address, in the variable NX_API_URL."
        {...form.field('port')}
      />
    </Form>
  );
}

function KeysCard(props: { keys: readonly Key[]; isOff: boolean; onChanged: () => void }) {
  const { keys, isOff, onChanged } = props;
  const [made, setMade] = useState<NewKey | null>(null);
  const [making, setMaking] = useState(false);
  const [leaving, setLeaving] = useState<Key | null>(null);
  const working = keys.filter((key) => keyState(key).works);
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
        {made && (
          <Notice tone="warn" title="Copy this key now. The app does not keep it.">
            <CodeView label={`Key “${made.info.name}”`} text={made.key} />
            {made.info.kind === 'agent' ? (
              <p>
                Give it to the program that runs the agent, in the variable <code>NX_API_KEY</code>.
                The guide says how. It opens only what an agent may do.
              </p>
            ) : (
              <p>
                Give it to your script in the variable <code>NX_API_KEY</code>. Whoever has the key
                can do on this computer what you can do in this app.
              </p>
            )}
            <Button onClick={() => setMade(null)}>I have stored it</Button>
          </Notice>
        )}
        {isOff && working.length > 0 && (
          <Notice tone="info" title="The API is off, so no key works at the moment." />
        )}
        {working.map((key) => (
          <EndsSoon
            key={key.id}
            what={`The key “${key.name}”`}
            at={key.ends_at}
            warnMinutes={WARN_MINUTES}
          >
            Make a new key and give it to your script before that.
          </EndsSoon>
        ))}
        <DataTable
          label="Keys"
          layout="fit"
          rows={keys}
          rowId={(key) => key.id}
          whenEmpty={
            <EmptyState title="No key yet">
              A script needs a key to call the app. Make one for each script, so that you can take
              back one without the others.
            </EmptyState>
          }
          columns={[
            {
              id: 'name',
              header: 'For',
              cell: (key) => (
                <>
                  {key.name}
                  {key.kind === 'agent' && ' (agent)'} <code>…{key.ending}</code>
                </>
              ),
              grow: 3,
            },
            { id: 'state', header: 'State', cell: (key) => <State value={key} />, grow: 3 },
            {
              id: 'last',
              header: 'Last call',
              cell: (key) => (key.last_used_at ? formatDateTime(key.last_used_at) : 'None yet'),
              grow: 2,
            },
            {
              id: 'action',
              header: 'Action',
              cell: (key) =>
                keyState(key).works && (
                  <Button
                    size="small"
                    aria-label={`Take back the key “${key.name}”`}
                    onClick={() => setLeaving(key)}
                  >
                    Take back
                  </Button>
                ),
            },
          ]}
        />
      </div>
      <Dialog open={making} title="Make a key" onClose={() => setMaking(false)}>
        <KeyForm
          onCancel={() => setMaking(false)}
          onMade={(key) => {
            setMade(key);
            setMaking(false);
            onChanged();
          }}
        />
      </Dialog>
      <ConfirmDialog
        open={leaving !== null}
        title={`Take back the key “${leaving?.name}”?`}
        confirmLabel="Take back the key"
        danger
        onClose={() => setLeaving(null)}
        onConfirm={async () => {
          const params = { path: { key_id: leaving?.id ?? '' } };
          await unwrap(engine.DELETE('/api/v1/api/keys/{key_id}', { params }));
          if (made?.info.id === leaving?.id) setMade(null);
          setLeaving(null);
          onChanged();
        }}
      >
        Scripts that use it get an error from their next call on. A key that was taken back never
        works again.
      </ConfirmDialog>
    </Card>
  );
}

export function keyState(
  key: Key,
  now = Date.now(),
): { tone: Tone; words: string; works: boolean } {
  if (key.taken_back_at) return { tone: 'quiet', words: 'Taken back', works: false };
  if (Date.parse(key.ends_at) <= now) return { tone: 'warn', words: 'Ended', works: false };
  return { tone: 'good', words: 'Works', works: true };
}

function State({ value }: { value: Key }) {
  const { tone, words, works } = keyState(value);
  const when = works ? `until ${formatDateTime(value.ends_at)}` : '';
  return (
    <>
      <StatusLabel tone={tone}>{words}</StatusLabel> {when}
    </>
  );
}

/** A day in the clock of this computer, as a date field has it. */
export function dayIn(days: number, now = new Date()): string {
  const day = new Date(now.getFullYear(), now.getMonth(), now.getDate() + days);
  const two = (number: number) => String(number).padStart(2, '0');
  return `${day.getFullYear()}-${two(day.getMonth() + 1)}-${two(day.getDate())}`;
}

function KeyForm(props: { onMade: (key: NewKey) => void; onCancel: () => void }) {
  const [first, last] = [dayIn(0), dayIn(LONGEST_DAYS - 1)];
  const form = useForm({
    initial: { kind: 'script' as Key['kind'], name: '', last_day: dayIn(FIRST_DAYS) },
    validate: ({ name, last_day }) => ({
      name: name.trim() ? null : 'Write what it is for.',
      last_day:
        last_day >= first && last_day <= last ? null : 'Choose a day from today to one year on.',
    }),
    onSubmit: async ({ kind, name, last_day }) => {
      const body = { kind, name, ends_at: new Date(`${last_day}T23:59:59`).toISOString() };
      props.onMade(await unwrap(engine.POST('/api/v1/api/keys', { body })));
    },
  });
  return (
    <Form form={form} submitLabel="Make the key" onCancel={props.onCancel}>
      <RadioField<Key['kind']> label="Who uses it" options={USERS} {...form.field('kind')} />
      <TextField
        label="What it is for"
        hint="For example “Night upload”. The activity log shows this name."
        maxLength={100}
        {...form.field('name')}
      />
      <TextField
        label="Last day"
        type="date"
        min={first}
        max={last}
        hint="After this day the key does not work any more. You can make a new one before."
        {...form.field('last_day')}
      />
    </Form>
  );
}
