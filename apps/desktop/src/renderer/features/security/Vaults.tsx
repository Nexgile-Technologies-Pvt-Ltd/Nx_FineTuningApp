/** Part of "Passwords and keys": the vaults of the company, where passwords can stay (SRC-3). */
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
  Load,
  Notice,
  type Problem,
  plural,
  RadioField,
  SelectField,
  StatusLabel,
  TextField,
  toProblem,
  useForm,
  useRequest,
} from '@nexgile/ui';
import { useState } from 'react';
import { engine } from '../../app/engine';
import { useProjectNames } from './projects';

type Vault = Schemas['VaultView'];
type Kind = Vault['kind'];
type Way = Schemas['VaultLogin']['way'];
type Values = ReturnType<typeof valuesOf>;
type TextName = { [K in keyof Values]: Values[K] extends string ? K : never }[keyof Values];

interface Login {
  title: string;
  /** What the app needs for it besides the password. */
  fields: Array<Input>;
  /** Without it there is no password at all. */
  credential?: string;
}
interface Input {
  name: TextName;
  label: string;
  hint?: string;
  example?: string;
  optional?: true;
}

const ADDRESS: Input = { name: 'address', label: 'Address' };
const KINDS: Record<
  Kind,
  { title: string; fields: Input[]; example: string; logins: Partial<Record<Way, Login>> }
> = {
  hashicorp: {
    title: 'HashiCorp Vault or OpenBao',
    example: 'claims/crm#password',
    fields: [
      { ...ADDRESS, example: 'https://vault.example.com:8200' },
      { name: 'mount', label: 'Secrets engine', hint: 'The path of the engine “KV”.' },
      {
        name: 'namespace',
        label: 'Namespace',
        optional: true,
        hint: 'Only if your vault has some.',
      },
    ],
    logins: {
      credential: {
        title: 'With an AppRole',
        fields: [{ name: 'client_id', label: 'Role ID' }],
        credential: 'Secret ID',
      },
      token: { title: 'With a token', fields: [], credential: 'Token' },
      computer: {
        title: 'The Kubernetes cluster says who the app is',
        fields: [{ name: 'role', label: 'Role', hint: 'The role in the login “kubernetes”.' }],
      },
    },
  },
  azure: {
    title: 'Azure Key Vault',
    example: 'claims-crm-password',
    fields: [{ ...ADDRESS, example: 'https://claims.vault.azure.net' }],
    logins: {
      credential: {
        title: 'With an app registration',
        fields: [
          { name: 'tenant', label: 'Directory (tenant) ID' },
          { name: 'client_id', label: 'Application (client) ID' },
        ],
        credential: 'Client secret',
      },
      computer: {
        title: 'Azure says who the app is',
        fields: [
          {
            name: 'client_id',
            label: 'Client ID of the managed identity',
            optional: true,
            hint: 'Only if this computer has several.',
          },
        ],
      },
    },
  },
  aws: {
    title: 'AWS Secrets Manager',
    example: 'claims/crm#password',
    fields: [
      { name: 'region', label: 'Region', example: 'eu-central-1' },
      {
        ...ADDRESS,
        optional: true,
        hint: 'Only for an endpoint of your own, inside your network.',
      },
    ],
    logins: {
      credential: {
        title: 'With an access key',
        fields: [{ name: 'client_id', label: 'Access key ID' }],
        credential: 'Secret access key',
      },
      computer: { title: 'The cluster in AWS says who the app is', fields: [] },
    },
  },
  google: {
    title: 'Google Secret Manager',
    example: 'claims-crm-password',
    fields: [{ name: 'google_project', label: 'Project ID in Google Cloud' }],
    logins: {
      credential: {
        title: 'With the key of a service account',
        fields: [],
        credential: 'The JSON file of the key, as text',
      },
      computer: { title: 'Google Cloud says who the app is', fields: [] },
    },
  },
};

export function VaultsCard({ onChanged }: { onChanged: () => void }) {
  const vaults = useRequest(
    (signal) => unwrap(engine.GET('/api/v1/security/vaults', { signal })),
    [],
  );
  const [adding, setAdding] = useState(false);
  const changed = () => {
    vaults.reload();
    onChanged();
  };
  return (
    <Card
      title="Your vaults"
      actions={
        <Button icon="add" onClick={() => setAdding(true)}>
          Add a vault
        </Button>
      }
    >
      <Load state={vaults} loadingLabel="Loading your vaults">
        {(found) => <VaultList vaults={found} onChanged={changed} />}
      </Load>
      <Dialog open={adding} size="large" title="Add a vault" onClose={() => setAdding(false)}>
        <VaultForm
          onCancel={() => setAdding(false)}
          onSaved={() => {
            setAdding(false);
            changed();
          }}
        />
      </Dialog>
    </Card>
  );
}

function VaultList({ vaults, onChanged }: { vaults: Vault[]; onChanged: () => void }) {
  const [changing, setChanging] = useState<Vault | null>(null);
  const [removing, setRemoving] = useState<Vault | null>(null);
  const { nameOf } = useProjectNames();
  const columns: Array<Column<Vault>> = [
    {
      id: 'name',
      header: 'Name',
      cell: (row) => (
        <>
          {row.name} <br />
          <small>{KINDS[row.kind].title}</small>
        </>
      ),
      minWidth: 9,
      grow: 1,
    },
    {
      id: 'for',
      header: 'For',
      cell: (row) => (row.project_id ? nameOf(row.project_id) : 'Every project'),
      minWidth: 7,
      grow: 1,
    },
    {
      id: 'example',
      header: 'Example of a reference',
      cell: (row) => <code>{row.example}</code>,
      minWidth: 12,
      grow: 2,
    },
    {
      id: 'state',
      header: 'State',
      cell: (row) =>
        row.failing_since ? (
          <StatusLabel tone="bad">Does not work</StatusLabel>
        ) : (
          <StatusLabel tone="good">Works</StatusLabel>
        ),
      minWidth: 8,
    },
    {
      id: 'used',
      header: 'In use',
      cell: (row) => plural(row.used_by.length, 'password', 'passwords'),
      minWidth: 6,
    },
    {
      id: 'change',
      header: 'Change',
      cell: (row) => (
        <div className="nx-row">
          <Test vault={row} onTested={onChanged} />
          <Button size="small" aria-label={`Change ${row.name}`} onClick={() => setChanging(row)}>
            Change
          </Button>
          <Button size="small" aria-label={`Remove ${row.name}`} onClick={() => setRemoving(row)}>
            Remove
          </Button>
        </div>
      ),
      minWidth: 16.5,
    },
  ];
  return (
    <div className="nx-stack">
      {vaults.length > 0 && (
        <p>
          In every form of the app, you can write a reference in place of a password. Then the app
          keeps only the reference, and asks the vault each time it needs the password.
        </p>
      )}
      {vaults
        .filter((one) => one.failing_since)
        .map((one) => (
          <Notice
            key={one.id}
            tone="bad"
            title={`“${one.name}” does not work. ${one.problem ?? ''}`}
          >
            {one.failing_since && `Since ${formatDateTime(one.failing_since)}. `}
            {one.next_step}
          </Notice>
        ))}
      <DataTable
        label="Your vaults"
        layout="fit"
        rows={vaults}
        rowId={(row) => row.id}
        columns={columns}
        whenEmpty={
          <EmptyState title="No vault yet">
            If your company keeps its passwords in a vault, they can stay there. The app then reads
            them when it needs them, and never saves one.
          </EmptyState>
        }
      />
      <Dialog
        open={changing !== null}
        size="large"
        title={`Change “${changing?.name ?? ''}”`}
        onClose={() => setChanging(null)}
      >
        {changing && (
          <VaultForm
            vault={changing}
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
        title={`Remove “${removing?.name ?? ''}” from this app?`}
        confirmLabel="Remove"
        onClose={() => setRemoving(null)}
        onConfirm={async () => {
          if (!removing) return;
          const params = { path: { vault_id: removing.id } };
          await unwrap(engine.DELETE('/api/v1/security/vaults/{vault_id}', { params }));
          setRemoving(null);
          onChanged();
        }}
      >
        The app forgets its login. The vault itself does not change. This works only when no
        password comes from it any more.
      </ConfirmDialog>
    </div>
  );
}

function Test({ vault, onTested }: { vault: Vault; onTested: () => void }) {
  const [busy, setBusy] = useState(false);
  const [said, setSaid] = useState<Problem | 'works' | null>(null);
  async function test() {
    setBusy(true);
    setSaid(null);
    try {
      const params = { path: { vault_id: vault.id } };
      await unwrap(engine.POST('/api/v1/security/vaults/{vault_id}/test', { params }));
      setSaid('works');
    } catch (error) {
      setSaid(toProblem(error));
    } finally {
      setBusy(false);
      onTested();
    }
  }
  return (
    <>
      <Button
        size="small"
        busy={busy}
        aria-label={`Test ${vault.name}`}
        onClick={() => void test()}
      >
        Test
      </Button>
      <Dialog
        open={said !== null}
        size="small"
        title={said === 'works' ? 'The vault works' : 'The vault does not work'}
        onClose={() => setSaid(null)}
      >
        {said === 'works' ? (
          <p>The app has logged in and read the secret for the test. Nobody gets to see it.</p>
        ) : (
          said && <ErrorState problem={said} compact />
        )}
      </Dialog>
    </>
  );
}

const valuesOf = (vault?: Vault) => ({
  name: vault?.name ?? '',
  kind: vault?.kind ?? ('hashicorp' as Kind),
  project: vault?.project_id ?? '',
  way: vault?.login.way ?? ('credential' as Way),
  address: vault?.login.address ?? '',
  internal: vault?.login.internal ?? false,
  mount: vault?.login.mount ?? 'secret',
  version: String(vault?.login.version ?? 2),
  namespace: vault?.login.namespace ?? '',
  login_path: vault?.login.login_path ?? '',
  client_id: vault?.login.client_id ?? '',
  role: vault?.login.role ?? '',
  tenant: vault?.login.tenant ?? '',
  region: vault?.login.region ?? '',
  google_project: vault?.login.google_project ?? '',
  begins_with: vault?.login.begins_with ?? '',
  test_path: vault?.login.test_path ?? '',
  credential: '',
});

const loginOf = ({ kind, way }: Values): Login =>
  KINDS[kind].logins[way] ?? (KINDS[kind].logins.credential as Login);

function VaultForm(props: { vault?: Vault; onSaved: () => void; onCancel: () => void }) {
  const { vault, onSaved, onCancel } = props;
  const projects = useProjectNames();
  const form = useForm({
    initial: valuesOf(vault),
    validate: (values) => {
      const problems: Partial<Record<keyof Values, string | null>> = {};
      for (const it of [...KINDS[values.kind].fields, ...loginOf(values).fields]) {
        if (!it.optional && !values[it.name].trim()) {
          problems[it.name] = `Fill in “${it.label}”.`;
        }
      }
      if (!/^[a-z0-9][a-z0-9-]{0,39}$/.test(values.name)) {
        problems.name = 'Use up to 40 small letters, digits and “-”.';
      }
      if (!values.test_path.trim()) problems.test_path = 'Enter a secret that the app may read.';
      if (loginOf(values).credential && !values.credential && !vault) {
        problems.credential = 'The app needs this to log in.';
      }
      return problems;
    },
    onSubmit: async (values) => {
      const { name, kind, project, credential, version, ...login } = values;
      const body = {
        login: {
          ...login,
          way: way(values),
          version: version === '1' ? (1 as const) : (2 as const),
        },
        credential: loginOf(values).credential && credential ? credential : null,
      };
      if (vault) {
        const params = { path: { vault_id: vault.id } };
        await unwrap(engine.PUT('/api/v1/security/vaults/{vault_id}', { params, body }));
      } else {
        const whole = { ...body, name, kind, project_id: project || null };
        await unwrap(engine.POST('/api/v1/security/vaults', { body: whole }));
      }
      onSaved();
    },
  });
  const { values } = form;
  const kind = KINDS[values.kind];
  const login = loginOf(values);
  const input = (it: Input) => (
    <TextField
      key={it.name}
      label={it.label}
      hint={it.hint}
      placeholder={it.example}
      optional={it.optional}
      {...form.field(it.name)}
    />
  );
  return (
    <Form form={form} submitLabel={vault ? 'Test and save' : 'Test and add'} onCancel={onCancel}>
      {!vault && (
        <>
          <SelectField
            label="Kind"
            options={Object.entries(KINDS).map(([value, { title }]) => ({
              value: value as Kind,
              label: title,
            }))}
            {...form.field('kind')}
          />
          <TextField
            label="Name"
            placeholder="claims"
            hint="It is part of every reference, so it cannot change later."
            {...form.field('name')}
          />
          <SelectField
            label="Who can use it"
            options={[
              { value: '', label: 'Every project' },
              ...projects.all.map((one) => ({ value: one.id, label: `Only ${one.name}` })),
            ]}
            {...form.field('project')}
          />
        </>
      )}
      {kind.fields.map(input)}
      {values.kind === 'hashicorp' && (
        <SelectField
          label="Version of the engine"
          options={[
            { value: '2', label: '2, which keeps earlier versions of a secret' },
            { value: '1', label: '1' },
          ]}
          {...form.field('version')}
        />
      )}
      {values.kind !== 'google' && (
        <CheckboxField label="It is inside your network" {...form.check('internal')} />
      )}
      <RadioField<Way>
        label="How the app logs in"
        options={Object.entries(kind.logins).map(([value, { title }]) => ({
          value: value as Way,
          label: title,
        }))}
        {...form.field('way')}
        value={way(values)}
      />
      {login.fields.map(input)}
      {login.credential && (
        <TextField
          label={login.credential}
          type="password"
          autoComplete="off"
          optional={vault !== undefined}
          hint={vault ? 'Leave it empty to keep the one from before.' : 'No screen shows it again.'}
          {...form.field('credential')}
        />
      )}
      <TextField
        label="Only what begins with"
        optional
        placeholder="claims"
        hint="Whoever builds in the project can use every password here. So choose a small part of the vault."
        {...form.field('begins_with')}
      />
      <TextField
        label="A secret to test with"
        placeholder={kind.example}
        hint="The app reads it now and never shows it. If it has several fields, add “#” and the name of one."
        {...form.field('test_path')}
      />
      <Hosts
        kind={values.kind}
        way={way(values)}
        address={values.kind === 'google' ? '' : values.address}
        region={values.kind === 'aws' ? values.region : ''}
      />
    </Form>
  );
}

/** What the app would connect to. The login of a cloud is not at the address of the vault. */
function Hosts({ kind, way, address, region }: Schemas['VaultPlace']) {
  const state = useRequest(
    (signal) =>
      unwrap(
        engine.POST('/api/v1/security/vaults/hosts', {
          body: { kind, way, address, region },
          signal,
        }),
      ),
    [kind, way, address, region],
  );
  if (state.status === 'error') {
    return <p>The app cannot say now what it would connect to. {state.problem.detail}</p>;
  }
  const hosts = state.status === 'ready' ? state.data.hosts : [];
  if (hosts.length === 0) return null;
  const all = new Intl.ListFormat('en', { type: 'conjunction' }).format(hosts);
  return <p>The app may then connect to {all}.</p>;
}

/** The other kinds have no login with a token. */
const way = (values: Values): Way =>
  KINDS[values.kind].logins[values.way] ? values.way : 'credential';
