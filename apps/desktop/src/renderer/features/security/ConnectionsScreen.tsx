/** What leaves this computer: allowed addresses, each connection, and the network (NFR-3). */
import { unwrap } from '@nexgile/api-client';
import {
  Button,
  Card,
  CheckboxField,
  type Column,
  ConfirmDialog,
  DataTable,
  Dialog,
  EmptyState,
  Form,
  formatBytes,
  formatDateTime,
  formatNumber,
  Load,
  Notice,
  RadioField,
  SearchField,
  SelectField,
  StatusLabel,
  TextField,
  Toolbar,
  useCursorRows,
  useForm,
  useRequest,
} from '@nexgile/ui';
import { useState } from 'react';
import { engine } from '../../app/engine';
import { useMe } from './rights';
import { SecurityFrame } from './SecurityFrame';
import {
  type Address,
  addressWords,
  CHOICES,
  CONNECTION_STATES,
  type Connection,
  type Destination,
  PURPOSES,
  type Purpose,
  purposeWords,
  REFUSALS,
} from './words';

const purposeColumn = {
  id: 'purpose',
  header: 'Purpose',
  cell: (row: { purpose: Purpose }) => purposeWords(row.purpose),
  minWidth: 13,
  grow: 2,
};
const addressColumn = {
  id: 'address',
  header: 'Address',
  cell: (row: { host: string; port: number }) => addressWords(row),
  minWidth: 13,
  grow: 2,
};

export function ConnectionsScreen() {
  // Everything here belongs together: a new permission changes what the lists show.
  const [version, setVersion] = useState(0);
  const reload = () => setVersion((old) => old + 1);
  const me = useMe();
  const mayChange = me.can('manage', null);
  return (
    <SecurityFrame active="/security/connections" me={me}>
      <p>
        The app connects only to addresses that you allowed, each for one purpose. It notes the
        address, the size and the time, and never what was sent.
      </p>
      <Allowed version={version} mayChange={mayChange} onChanged={reload} />
      <Destinations version={version} />
      <Connections version={version} />
      {mayChange && <Network onChanged={reload} />}
    </SecurityFrame>
  );
}

// -- allowed addresses ---------------------------------------------------------------------- //

function Allowed({
  version,
  mayChange,
  onChanged,
}: {
  version: number;
  mayChange: boolean;
  onChanged: () => void;
}) {
  const [adding, setAdding] = useState(false);
  const [removing, setRemoving] = useState<Address | null>(null);
  const addresses = useRequest(
    (signal) => unwrap(engine.GET('/api/v1/security/allowed-addresses', { signal })),
    [version],
  );
  const change: Column<Address> = {
    id: 'remove',
    header: 'Change',
    cell: (row) => (
      <Button
        size="small"
        blockedReason={
          row.managed ? 'Your company set this address. Ask the person who manages the app.' : null
        }
        onClick={() => setRemoving(row)}
      >
        Take back
      </Button>
    ),
  };
  const add = mayChange && (
    <Button icon="add" onClick={() => setAdding(true)}>
      Allow an address
    </Button>
  );
  return (
    <Card title="Allowed addresses" actions={add}>
      <Load
        state={addresses}
        loadingLabel="Loading the allowed addresses"
        isEmpty={(list) => list.length === 0}
        whenEmpty={
          <EmptyState title="No address is allowed">
            Nothing leaves this computer. When you connect a source or a hosted model, the app asks
            you for its address.
          </EmptyState>
        }
      >
        {(list) => (
          <DataTable
            label="Allowed addresses"
            layout="fit"
            rows={list}
            rowId={(row) => row.id}
            columns={[
              addressColumn,
              purposeColumn,
              {
                id: 'internal',
                header: 'Inside your network',
                cell: (row) => (row.internal ? 'Allowed' : 'Not allowed'),
              },
              { id: 'note', header: 'Note', cell: (row) => row.note, grow: 2 },
              { id: 'added', header: 'Allowed on', cell: (row) => formatDateTime(row.added_at) },
              ...(mayChange ? [change] : []),
            ]}
          />
        )}
      </Load>
      <Dialog open={adding} title="Allow an address" onClose={() => setAdding(false)}>
        <AllowForm
          onCancel={() => setAdding(false)}
          onSaved={() => {
            setAdding(false);
            onChanged();
          }}
        />
      </Dialog>
      <ConfirmDialog
        open={removing !== null}
        title={`Take back “${removing ? addressWords(removing) : ''}”?`}
        confirmLabel="Take back the permission"
        onClose={() => setRemoving(null)}
        onConfirm={async () => {
          if (!removing) return;
          const path = { params: { path: { address_id: removing.id } } };
          await unwrap(engine.DELETE('/api/v1/security/allowed-addresses/{address_id}', path));
          setRemoving(null);
          onChanged();
        }}
      >
        From now on the app does not connect to it for this purpose. What was sent already cannot be
        brought back.
      </ConfirmDialog>
    </Card>
  );
}

function AllowForm(props: { onSaved: () => void; onCancel: () => void }) {
  const form = useForm({
    initial: { host: '', port: '443', purpose: '' as Purpose | '', internal: false, note: '' },
    validate: (values) => {
      const port = Number(values.port);
      const whole = Number.isInteger(port) && port >= 1 && port <= 65535;
      return {
        host: values.host.trim() ? null : 'Enter the name of the server.',
        port: whole ? null : 'Enter a number from 1 to 65535.',
        purpose: values.purpose ? null : 'Choose what the app may do there.',
      };
    },
    onSubmit: async ({ host, port, purpose, internal, note }) => {
      if (!purpose) return;
      const body = { host: host.trim(), port: Number(port), purpose, internal, note: note.trim() };
      await unwrap(engine.POST('/api/v1/security/allowed-addresses', { body }));
      props.onSaved();
    },
  });
  return (
    <Form form={form} submitLabel="Allow the address" onCancel={props.onCancel}>
      <TextField
        label="Address"
        hint="Only the name of the server, for example contoso.sharepoint.com. A star covers every name below: *.example.com."
        {...form.field('host')}
      />
      <TextField label="Port" inputMode="numeric" {...form.field('port')} />
      <SelectField<Purpose>
        label="Purpose"
        placeholder="Choose a purpose"
        options={CHOICES.map((value) => ({ value, label: PURPOSES[value] }))}
        {...form.field('purpose')}
      />
      <CheckboxField
        label="It may lead to a computer inside your network"
        hint="Choose this only for a computer that you know, such as your own model server."
        {...form.check('internal')}
      />
      <TextField label="Note" optional hint="Why it is allowed." {...form.field('note')} />
    </Form>
  );
}

// -- what happened ------------------------------------------------------------------------------ //

function Destinations({ version }: { version: number }) {
  const destinations = useRequest(
    (signal) => unwrap(engine.GET('/api/v1/security/destinations', { signal })),
    [version],
  );
  const columns: Array<Column<Destination>> = [
    addressColumn,
    purposeColumn,
    {
      id: 'connections',
      header: 'Connections',
      cell: (row) => formatNumber(row.connections - row.refused),
      align: 'end',
    },
    { id: 'refused', header: 'Refused', cell: (row) => formatNumber(row.refused), align: 'end' },
    { id: 'sent', header: 'Sent', cell: (row) => formatBytes(row.bytes_sent), align: 'end' },
    {
      id: 'received',
      header: 'Received',
      cell: (row) => formatBytes(row.bytes_received),
      align: 'end',
    },
    { id: 'last', header: 'Last time', cell: (row) => formatDateTime(row.last_at), minWidth: 11 },
  ];
  return (
    <Card title="Where the app connected to">
      <Load
        state={destinations}
        loadingLabel="Loading the addresses"
        isEmpty={(list) => list.length === 0}
        whenEmpty={
          <EmptyState title="No connection in the last 90 days">
            Nothing left this computer through the app, and nothing tried to.
          </EmptyState>
        }
      >
        {(list) => (
          <DataTable
            label="Where the app connected to"
            layout="fit"
            rows={list}
            rowId={(row) => `${row.purpose} ${row.host} ${row.port}`}
            columns={columns}
          />
        )}
      </Load>
    </Card>
  );
}

type StateFilter = 'all' | Connection['state'];

const connectionColumns: Array<Column<Connection>> = [
  {
    id: 'started',
    header: 'Time',
    cell: (row) => formatDateTime(row.started_at, { seconds: true }),
    minWidth: 12,
  },
  addressColumn,
  purposeColumn,
  {
    id: 'state',
    header: 'Result',
    cell: (row) => (
      <StatusLabel tone={CONNECTION_STATES[row.state].tone}>
        {row.refusal ? REFUSALS[row.refusal] : CONNECTION_STATES[row.state].words}
      </StatusLabel>
    ),
    minWidth: 12,
    grow: 2,
  },
  { id: 'sent', header: 'Sent', cell: (row) => formatBytes(row.bytes_sent), align: 'end' },
  {
    id: 'received',
    header: 'Received',
    cell: (row) => formatBytes(row.bytes_received),
    align: 'end',
  },
];

function Connections({ version }: { version: number }) {
  const [host, setHost] = useState('');
  const [state, setState] = useState<StateFilter>('all');
  const rows = useCursorRows<Connection>(
    async ({ cursor, limit, signal }) => {
      const query = {
        limit,
        ...(cursor && { cursor }),
        ...(host.trim() && { host: host.trim() }),
        ...(state !== 'all' && { state }),
      };
      const page = await unwrap(
        engine.GET('/api/v1/security/connections', { params: { query }, signal }),
      );
      return { items: page.items, nextCursor: page.next_cursor ?? null };
    },
    [host, state, version],
  );
  return (
    <Card title="Each connection">
      <div className="nx-stack">
        <Toolbar label="Filters">
          <SearchField
            label="Search addresses"
            placeholder="Search addresses"
            value={host}
            onChange={setHost}
          />
          <SelectField<StateFilter>
            label="Result"
            value={state}
            onChange={setState}
            options={[
              { value: 'all', label: 'All results' },
              { value: 'done', label: 'Done' },
              { value: 'refused', label: 'Refused' },
              { value: 'failed', label: 'Failed' },
              { value: 'open', label: 'Open' },
            ]}
          />
        </Toolbar>
        <DataTable
          label="Each connection"
          columns={connectionColumns}
          rows={rows}
          rowId={(row) => row.id}
          whenEmpty={
            <EmptyState
              title={host || state !== 'all' ? 'No connection matches' : 'No connection yet'}
            />
          }
        />
      </div>
    </Card>
  );
}

// -- network --------------------------------------------------------------------------------------- //

type ProxyChoice = 'system' | 'none' | 'own';

function Network({ onChanged }: { onChanged: () => void }) {
  const settings = useRequest(
    (signal) => unwrap(engine.GET('/api/v1/security/network-settings', { signal })),
    [],
  );
  return (
    <Card title="Your network">
      <Load state={settings} loadingLabel="Loading the settings of the network">
        {(loaded) => <NetworkForm loaded={loaded} onSaved={onChanged} />}
      </Load>
    </Card>
  );
}

function NetworkForm(props: {
  loaded: { offline: boolean; proxy: string; certificate_file?: string | null };
  onSaved: () => void;
}) {
  const [saved, setSaved] = useState(props.loaded);
  const [isNew, setIsNew] = useState(false);
  const own = saved.proxy !== 'system' && saved.proxy !== 'none';
  const form = useForm({
    initial: {
      offline: saved.offline,
      proxy: (own ? 'own' : saved.proxy) as ProxyChoice,
      address: own ? saved.proxy : '',
      certificates: saved.certificate_file ?? '',
    },
    validate: (values) => ({
      address:
        values.proxy === 'own' && !values.address.trim() ? 'Enter the address of the proxy.' : null,
    }),
    onSubmit: async (values) => {
      const proxy = values.proxy === 'own' ? values.address.trim() : values.proxy;
      const certificates = values.certificates.trim();
      const body = {
        ...(values.offline !== saved.offline && { offline: values.offline }),
        ...(proxy !== saved.proxy && { proxy }),
        ...(certificates !== (saved.certificate_file ?? '') && { certificate_file: certificates }),
      };
      setSaved(await unwrap(engine.PATCH('/api/v1/security/network-settings', { body })));
      setIsNew(true);
      props.onSaved();
    },
  });
  return (
    <div className="nx-stack">
      {isNew && !form.dirty && <Notice tone="good" title="The settings were saved." />}
      <Form form={form} submitLabel="Save the settings">
        <CheckboxField
          label="Work offline"
          hint="The app then connects to no address, also not to the allowed ones."
          {...form.check('offline')}
        />
        <RadioField<ProxyChoice>
          label="Proxy"
          options={[
            { value: 'system', label: 'As in the settings of this computer' },
            { value: 'none', label: 'No proxy' },
            { value: 'own', label: 'Another proxy' },
          ]}
          {...form.field('proxy')}
        />
        {form.values.proxy === 'own' && (
          <TextField
            label="Address of the proxy"
            hint="For example proxy.example.com:8080, without a user name and a password."
            {...form.field('address')}
          />
        )}
        <TextField
          label="File with the certificates of your company"
          optional
          hint="The app already trusts the certificates that this computer trusts. Name a PEM file only when yours is not installed there."
          {...form.field('certificates')}
        />
      </Form>
    </div>
  );
}
