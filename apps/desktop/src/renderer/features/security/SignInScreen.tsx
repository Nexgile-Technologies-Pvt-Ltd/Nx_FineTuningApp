/**
 * How people sign in to the team server (ADM-1): its address, the login services of the company, which group
 * gets which role, and how long a session lasts. It uses only the routes that the code for the first setup
 * opens, so the first admin can do everything here.
 */
import { type Schemas, unwrap } from '@nexgile/api-client';
import {
  Button,
  Card,
  CheckboxField,
  CodeView,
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
  SelectField,
  StatusLabel,
  TextAreaField,
  TextField,
  toProblem,
  useForm,
  useRequest,
} from '@nexgile/ui';
import { useState } from 'react';
import { engine } from '../../app/engine';
import { PeopleList } from './PeopleList';
import { useProjectNames } from './projects';
import { useMe } from './rights';
import { SecurityFrame } from './SecurityFrame';
import { ROLES } from './words';

type Settings = Schemas['IdentityView'];
type Provider = Schemas['ProviderView'];
type Rule = Schemas['RoleRuleView'];
type Role = Schemas['Role'];

const KINDS: Record<Provider['kind'], string> = { oidc: 'OIDC', saml: 'SAML' };

export function SignInScreen() {
  return (
    <SecurityFrame active="/security/sign-in" me={useMe()}>
      <SignInSettings />
    </SecurityFrame>
  );
}

/** Everything below the head, also for the first setup, when nobody can open another screen yet. */
export function SignInSettings() {
  const settings = useRequest(
    (signal) => unwrap(engine.GET('/api/v1/security/identity', { signal })),
    [],
  );
  const { reload } = settings;
  return (
    <Load state={settings} loadingLabel="Loading the settings of the login">
      {(found) => (
        <div className="nx-stack">
          {found.setup_is_open && <Steps found={found} />}
          <Address found={found} onSaved={reload} />
          <Providers found={found} onChanged={reload} />
          <Rules found={found} onChanged={reload} />
          <Limits found={found} onSaved={reload} />
        </div>
      )}
    </Load>
  );
}

// -- first setup --------------------------------------------------------------------------------- //

const isForAdmins = (rule: Rule) => rule.role === 'admin' && !rule.project_id;

function Steps({ found }: { found: Settings }) {
  const steps = [
    { done: !!found.address, words: 'Enter the address of this server.' },
    { done: found.providers.length > 0, words: 'Add the login service of your company.' },
    {
      done: found.role_rules.some(isForAdmins),
      words: 'Give a group that you belong to the role “Admin” for all projects.',
    },
    { done: false, words: 'Sign in. The setup code stops working when the first admin is in.' },
  ];
  return (
    <Notice tone="info" title="First setup: nobody has signed in as an admin yet.">
      <ol>
        {steps.map((step) => (
          <li key={step.words}>
            <StatusLabel tone={step.done ? 'good' : 'quiet'}>
              {step.done ? 'Done' : 'To do'}
            </StatusLabel>{' '}
            {step.words}
          </li>
        ))}
      </ol>
    </Notice>
  );
}

// -- address ---------------------------------------------------------------------------------------- //

function Address({ found, onSaved }: { found: Settings; onSaved: () => void }) {
  const form = useForm({
    initial: { address: found.address ?? '' },
    validate: ({ address }) => ({
      address: /^https:\/\/[^/\s]+\/?$/.test(address.trim())
        ? null
        : 'Enter an address such as https://nx.example.com, without a path.',
    }),
    onSubmit: async ({ address }) => {
      const body = { address: address.trim() };
      await unwrap(engine.PUT('/api/v1/security/identity/address', { body }));
      onSaved();
    },
  });
  const [oidc, saml] = found.answer_addresses;
  return (
    <Card title="Address of this server">
      <div className="nx-stack">
        <Form form={form} submitLabel="Save the address">
          <TextField
            label="Address"
            hint="What people type to reach this server. The login service sends its answers there."
            {...form.field('address')}
          />
        </Form>
        {oidc && saml && (
          <CodeView
            label="Enter these at your login service"
            text={[
              `Redirect address (OIDC): ${oidc}`,
              `Answer address (SAML): ${saml}`,
              `Metadata of this app (SAML): ${found.address}/api/v1/security/sign-in/saml/metadata`,
            ].join('\n')}
          />
        )}
      </div>
    </Card>
  );
}

// -- login services ------------------------------------------------------------------------------------ //

type Doing =
  | { what: 'oidc' | 'saml' }
  | { what: 'secret' | 'certificates' | 'people' | 'remove'; provider: Provider };

function Providers({ found, onChanged }: { found: Settings; onChanged: () => void }) {
  const [doing, setDoing] = useState<Doing | null>(null);
  const [checked, setChecked] = useState<{ name: string; problem: Problem | null } | null>(null);
  const [checking, setChecking] = useState<string | null>(null);
  const close = () => setDoing(null);
  const saved = () => {
    close();
    onChanged();
  };
  // It is read again after a change, so that the dialog shows the new certificates.
  const chosen =
    doing && 'provider' in doing
      ? found.providers.find((one) => one.id === doing.provider.id)
      : undefined;

  async function check(provider: Provider) {
    setChecking(provider.id);
    setChecked(null);
    try {
      const params = { path: { provider_id: provider.id } };
      await unwrap(
        engine.POST('/api/v1/security/identity/providers/{provider_id}/check', { params }),
      );
      setChecked({ name: provider.name, problem: null });
      onChanged();
    } catch (error) {
      setChecked({ name: provider.name, problem: toProblem(error) });
    } finally {
      setChecking(null);
    }
  }

  const columns: Array<Column<Provider>> = [
    {
      id: 'name',
      header: 'Name',
      cell: (row) => `${row.name} (${KINDS[row.kind]})`,
      minWidth: 9,
    },
    { id: 'address', header: 'Calls itself', cell: (row) => row.address, minWidth: 11, grow: 2 },
    {
      id: 'ends',
      header: 'Certificates',
      cell: (row) => <Certificates provider={row} />,
      minWidth: 10,
      grow: 2,
    },
    { id: 'people', header: 'Who gets in', cell: whoGetsIn, minWidth: 9 },
    {
      id: 'change',
      header: 'Change',
      cell: (row) => (
        <div className="nx-row">
          <Button size="small" busy={checking === row.id} onClick={() => void check(row)}>
            Check
          </Button>
          {row.kind === 'oidc' ? (
            <Button size="small" onClick={() => setDoing({ what: 'secret', provider: row })}>
              New client secret
            </Button>
          ) : (
            <Button size="small" onClick={() => setDoing({ what: 'certificates', provider: row })}>
              Certificates
            </Button>
          )}
          <Button size="small" onClick={() => setDoing({ what: 'people', provider: row })}>
            People list
          </Button>
          <Button size="small" onClick={() => setDoing({ what: 'remove', provider: row })}>
            Remove
          </Button>
        </div>
      ),
      minWidth: 14,
      grow: 2,
    },
  ];
  const blocked = found.address ? null : 'Save the address of this server first.';
  return (
    <Card
      title="Login services"
      actions={
        <div className="nx-row">
          <Button icon="add" blockedReason={blocked} onClick={() => setDoing({ what: 'oidc' })}>
            Add with OIDC
          </Button>
          <Button icon="add" blockedReason={blocked} onClick={() => setDoing({ what: 'saml' })}>
            Add with SAML
          </Button>
        </div>
      }
    >
      <div className="nx-stack">
        {checked && !checked.problem && (
          <Notice tone="good" title={`“${checked.name}” answers, and its description fits.`} />
        )}
        {checked?.problem && <ErrorState problem={checked.problem} compact />}
        <DataTable
          label="Login services"
          layout="fit"
          rows={found.providers}
          rowId={(row) => row.id}
          columns={columns}
          whenEmpty={
            <EmptyState title="No login service yet">
              People sign in with the account of your company, for example Microsoft Entra ID, Okta,
              Google or AD FS. The app never sees a password.
            </EmptyState>
          }
        />
      </div>
      <Dialog open={doing?.what === 'oidc'} title="Add a login service with OIDC" onClose={close}>
        <OidcForm onSaved={saved} onCancel={close} />
      </Dialog>
      <Dialog open={doing?.what === 'saml'} title="Add a login service with SAML" onClose={close}>
        <SamlForm onSaved={saved} onCancel={close} />
      </Dialog>
      <Dialog open={doing?.what === 'secret'} title="New client secret" onClose={close}>
        {chosen && <SecretForm provider={chosen} onSaved={saved} onCancel={close} />}
      </Dialog>
      <Dialog
        open={doing?.what === 'certificates'}
        title={`Certificates of “${chosen?.name ?? ''}”`}
        onClose={close}
      >
        {chosen && <CertificateList provider={chosen} onChanged={onChanged} />}
      </Dialog>
      <Dialog
        open={doing?.what === 'people'}
        title={`People list of “${chosen?.name ?? ''}”`}
        onClose={close}
      >
        {chosen && <PeopleList provider={chosen} onChanged={onChanged} />}
      </Dialog>
      <ConfirmDialog
        open={doing?.what === 'remove'}
        title={`Remove “${chosen?.name ?? ''}”?`}
        confirmLabel="Remove the login service"
        danger
        onClose={close}
        onConfirm={async () => {
          if (!chosen) return;
          const params = { path: { provider_id: chosen.id } };
          await unwrap(
            engine.DELETE('/api/v1/security/identity/providers/{provider_id}', { params }),
          );
          saved();
        }}
      >
        Everybody who came through it is signed out now, and its roles for groups are gone. Without
        another login service nobody can sign in.
      </ConfirmDialog>
    </Card>
  );
}

function whoGetsIn({ people_list }: Provider): string {
  if (!people_list) return 'Each sign-in says it';
  return people_list.decides
    ? `${people_list.people} people from its list`
    : `Each sign-in says it. ${people_list.people} people in its list`;
}

function Certificates({ provider }: { provider: Provider }) {
  if (provider.kind === 'oidc') return <>Renewed by the login service</>;
  const last = provider.certificates.map((one) => one.ends_at).sort()[0];
  if (!last) return <StatusLabel tone="bad">None</StatusLabel>;
  if (provider.ends_soon_at)
    return (
      <StatusLabel tone="warn">
        The login stops on {formatDateTime(provider.ends_soon_at)}. Add the next one.
      </StatusLabel>
    );
  return <>Good until {formatDateTime(last)}</>;
}

interface Closing {
  onSaved: () => void;
  onCancel: () => void;
}

const needed = (text: string, words: string) => (text.trim() ? null : words);

function OidcForm(props: Closing) {
  const form = useForm({
    initial: {
      name: '',
      issuer: '',
      client_id: '',
      client_secret: '',
      scopes: 'openid profile email',
      groups_claim: 'groups',
      subject_claim: 'sub',
      internal: false,
    },
    validate: (values) => ({
      name: needed(values.name, 'Enter a name that your people know.'),
      issuer: /^https:\/\/\S+$/.test(values.issuer.trim())
        ? null
        : 'Enter the address of the issuer. It starts with https://.',
      client_id: needed(values.client_id, 'Enter the client ID.'),
      scopes: /(^|\s)openid(\s|$)/.test(values.scopes) ? null : '“openid” has to be one of them.',
      groups_claim: needed(values.groups_claim, 'Enter the name of the field.'),
      subject_claim: needed(values.subject_claim, 'Enter the name of the field.'),
    }),
    onSubmit: async (values) => {
      const body = {
        name: values.name.trim(),
        issuer: values.issuer.trim(),
        client_id: values.client_id.trim(),
        client_secret: values.client_secret || null,
        scopes: values.scopes.trim(),
        groups_claim: values.groups_claim.trim(),
        subject_claim: values.subject_claim.trim(),
        internal: values.internal,
      };
      await unwrap(engine.POST('/api/v1/security/identity/providers/oidc', { body }));
      props.onSaved();
    },
  });
  return (
    <Form form={form} submitLabel="Add the login service" onCancel={props.onCancel}>
      <TextField label="Name" hint="People see it on the button." {...form.field('name')} />
      <TextField
        label="Issuer"
        hint="Your login service shows it, for example https://login.microsoftonline.com/<tenant>/v2.0."
        {...form.field('issuer')}
      />
      <TextField label="Client ID" {...form.field('client_id')} />
      <TextField
        label="Client secret"
        type="password"
        autoComplete="off"
        optional
        hint="It goes into the secret store of the server, and no screen shows it again."
        {...form.field('client_secret')}
      />
      <TextField
        label="Scopes"
        hint="What the app asks for. Okta needs “groups” as well."
        {...form.field('scopes')}
      />
      <TextField
        label="Field with the groups"
        hint="The roles come from it. Most services call it “groups”."
        {...form.field('groups_claim')}
      />
      <TextField
        label="Field that never changes for a person"
        hint="“sub” is right for nearly every service."
        {...form.field('subject_claim')}
      />
      <CheckboxField label="The login service is inside your network" {...form.check('internal')} />
    </Form>
  );
}

function SamlForm(props: Closing) {
  const form = useForm({
    initial: {
      name: '',
      metadata: '',
      groups_attribute: 'groups',
      name_attribute: 'name',
      email_attribute: 'email',
    },
    validate: (values) => ({
      name: needed(values.name, 'Enter a name that your people know.'),
      metadata: needed(values.metadata, 'Paste the metadata of the login service.'),
      groups_attribute: needed(values.groups_attribute, 'Enter the name of the attribute.'),
      name_attribute: needed(values.name_attribute, 'Enter the name of the attribute.'),
      email_attribute: needed(values.email_attribute, 'Enter the name of the attribute.'),
    }),
    onSubmit: async (values) => {
      const body = { ...values, name: values.name.trim() };
      await unwrap(engine.POST('/api/v1/security/identity/providers/saml', { body }));
      props.onSaved();
    },
  });
  return (
    <Form form={form} submitLabel="Add the login service" onCancel={props.onCancel}>
      <TextField label="Name" hint="People see it on the button." {...form.field('name')} />
      <TextAreaField
        label="Metadata"
        rows={8}
        hint="The text of the metadata file (XML) that your login service offers."
        {...form.field('metadata')}
      />
      <TextField label="Attribute with the groups" {...form.field('groups_attribute')} />
      <TextField label="Attribute with the name" {...form.field('name_attribute')} />
      <TextField label="Attribute with the email address" {...form.field('email_attribute')} />
    </Form>
  );
}

function SecretForm({ provider, onSaved, onCancel }: Closing & { provider: Provider }) {
  const form = useForm({
    initial: { client_secret: '' },
    validate: ({ client_secret }) => ({
      client_secret: needed(client_secret, 'Enter the new client secret.'),
    }),
    onSubmit: async (body) => {
      const params = { path: { provider_id: provider.id } };
      await unwrap(
        engine.PUT('/api/v1/security/identity/providers/{provider_id}/client-secret', {
          params,
          body,
        }),
      );
      onSaved();
    },
  });
  return (
    <Form form={form} submitLabel="Save the client secret" onCancel={onCancel}>
      <TextField
        label={`Client secret of “${provider.name}”`}
        type="password"
        autoComplete="off"
        hint="It counts from the next sign-in on. Nobody is signed out."
        {...form.field('client_secret')}
      />
    </Form>
  );
}

function CertificateList({ provider, onChanged }: { provider: Provider; onChanged: () => void }) {
  const [problem, setProblem] = useState<Problem | null>(null);
  const form = useForm({
    initial: { certificate: '' },
    validate: ({ certificate }) => ({
      certificate: needed(certificate, 'Paste the certificate.'),
    }),
    onSubmit: async (body) => {
      const params = { path: { provider_id: provider.id } };
      await unwrap(
        engine.POST('/api/v1/security/identity/providers/{provider_id}/certificates', {
          params,
          body,
        }),
      );
      form.set('certificate', '');
      onChanged();
    },
  });
  async function remove(fingerprint: string) {
    setProblem(null);
    try {
      const params = { path: { provider_id: provider.id, fingerprint } };
      await unwrap(
        engine.DELETE(
          '/api/v1/security/identity/providers/{provider_id}/certificates/{fingerprint}',
          { params },
        ),
      );
      onChanged();
    } catch (error) {
      setProblem(toProblem(error));
    }
  }
  return (
    <div className="nx-stack">
      <p>
        Add the next certificate before the login service changes to it. Both count, so nobody
        notices the change. Then remove the old one.
      </p>
      {problem && <ErrorState problem={problem} compact />}
      <DataTable
        label="Certificates"
        layout="fit"
        rows={provider.certificates}
        rowId={(row) => row.fingerprint}
        columns={[
          { id: 'print', header: 'Fingerprint', cell: (row) => row.fingerprint, grow: 3 },
          { id: 'ends', header: 'Good until', cell: (row) => formatDateTime(row.ends_at) },
          {
            id: 'remove',
            header: 'Change',
            cell: (row) => (
              <Button
                size="small"
                blockedReason={
                  provider.certificates.length > 1
                    ? null
                    : 'It is the only one. Add the next one first.'
                }
                onClick={() => void remove(row.fingerprint)}
              >
                Remove
              </Button>
            ),
          },
        ]}
      />
      <Form form={form} submitLabel="Add the certificate">
        <TextAreaField
          label="Next certificate"
          rows={6}
          hint="The text of the certificate, with or without the BEGIN and END lines."
          {...form.field('certificate')}
        />
      </Form>
    </div>
  );
}

// -- roles for groups -------------------------------------------------------------------------------------- //

const EVERY_PROJECT = 'all';

function Rules({ found, onChanged }: { found: Settings; onChanged: () => void }) {
  const [adding, setAdding] = useState(false);
  const [removing, setRemoving] = useState<Rule | null>(null);
  const { nameOf } = useProjectNames();
  const providerOf = (rule: Rule) =>
    found.providers.find((one) => one.id === rule.provider_id)?.name ?? '';
  const columns: Array<Column<Rule>> = [
    { id: 'group', header: 'Group', cell: (row) => row.group, minWidth: 12, grow: 2 },
    { id: 'provider', header: 'Login service', cell: providerOf, minWidth: 9 },
    { id: 'role', header: 'Role', cell: (row) => row.role_title, minWidth: 7 },
    {
      id: 'project',
      header: 'Project',
      cell: (row) => (row.project_id ? nameOf(row.project_id) : 'All projects'),
      minWidth: 10,
    },
    {
      id: 'remove',
      header: 'Change',
      cell: (row) => (
        <Button size="small" onClick={() => setRemoving(row)}>
          Take away
        </Button>
      ),
    },
  ];
  return (
    <Card
      title="Which group gets which role"
      actions={
        <Button
          icon="add"
          blockedReason={found.providers.length > 0 ? null : 'Add a login service first.'}
          onClick={() => setAdding(true)}
        >
          Give a role to a group
        </Button>
      }
    >
      <div className="nx-stack">
        <p>
          The groups come from the login service. Somebody who is in no group with a role cannot
          sign in. A change counts from the next request on.
        </p>
        <DataTable
          label="Which group gets which role"
          layout="fit"
          rows={found.role_rules}
          rowId={(row) => row.id}
          columns={columns}
          whenEmpty={<EmptyState title="No group has a role yet">Nobody can sign in.</EmptyState>}
        />
      </div>
      <Dialog open={adding} title="Give a role to a group" onClose={() => setAdding(false)}>
        <RuleForm
          providers={found.providers}
          onCancel={() => setAdding(false)}
          onSaved={() => {
            setAdding(false);
            onChanged();
          }}
        />
      </Dialog>
      <ConfirmDialog
        open={removing !== null}
        title={`Take the role “${removing?.role_title ?? ''}” away from “${removing?.group ?? ''}”?`}
        confirmLabel="Take the role away"
        onClose={() => setRemoving(null)}
        onConfirm={async () => {
          if (!removing) return;
          const params = { path: { rule_id: removing.id } };
          await unwrap(engine.DELETE('/api/v1/security/identity/role-rules/{rule_id}', { params }));
          setRemoving(null);
          onChanged();
        }}
      >
        It counts from the next request on, also for people who are signed in. Roles from other
        groups stay.
      </ConfirmDialog>
    </Card>
  );
}

const isBuiltIn = (role: string): role is Role => Object.hasOwn(ROLES, role);

function RuleForm({ providers, onSaved, onCancel }: Closing & { providers: Provider[] }) {
  const { all } = useProjectNames();
  // The code for the first setup does not open them, and then there are none yet.
  const custom = useRequest(
    (signal) => unwrap(engine.GET('/api/v1/security/custom-roles', { signal })),
    [],
  );
  const customRoles = custom.status === 'ready' ? custom.data : [];
  const form = useForm({
    initial: {
      provider_id: providers.length === 1 ? (providers[0]?.id ?? '') : '',
      group: '',
      role: '',
      project: EVERY_PROJECT,
    },
    validate: (values) => ({
      provider_id: values.provider_id ? null : 'Choose the login service.',
      group: needed(values.group, 'Enter the group as the login service sends it.'),
      role: values.role ? null : 'Choose a role.',
    }),
    onSubmit: async ({ provider_id, group, role, project }) => {
      const project_id = project === EVERY_PROJECT ? null : project;
      const body = { provider_id, group: group.trim(), role, project_id };
      await unwrap(engine.POST('/api/v1/security/identity/role-rules', { body }));
      onSaved();
    },
  });
  const role = form.values.role;
  return (
    <Form form={form} submitLabel="Give the role" onCancel={onCancel}>
      <SelectField
        label="Login service"
        placeholder="Choose a login service"
        options={providers.map((one) => ({ value: one.id, label: one.name }))}
        {...form.field('provider_id')}
      />
      <TextField
        label="Group"
        hint="Exactly as the login service sends it. Microsoft Entra ID sends the ID of the group, and not its name."
        {...form.field('group')}
      />
      <SelectField
        label="Role"
        placeholder="Choose a role"
        options={[
          ...Object.entries(ROLES).map(([value, { title }]) => ({ value, label: title })),
          ...customRoles.map((one) => ({ value: one.key, label: one.title })),
        ]}
        {...form.field('role')}
      />
      {isBuiltIn(role) && <p>{ROLES[role].explains}</p>}
      <SelectField
        label="Project"
        options={[
          { value: EVERY_PROJECT, label: 'All projects' },
          ...all.map((one) => ({ value: one.id, label: one.name })),
        ]}
        {...form.field('project')}
      />
    </Form>
  );
}

// -- limits --------------------------------------------------------------------------------------------------- //

const wholeNumber = (text: string, least: number, most: number): string | null =>
  /^\d+$/.test(text.trim()) && Number(text) >= least && Number(text) <= most
    ? null
    : `Enter a whole number from ${least} to ${most}.`;

function Limits({ found, onSaved }: { found: Settings; onSaved: () => void }) {
  const form = useForm({
    initial: {
      longest: String(found.limits.longest_minutes),
      idle: String(found.limits.idle_minutes),
    },
    validate: ({ longest, idle }) => ({
      longest: wholeNumber(longest, 15, 1440),
      idle: wholeNumber(idle, 5, Number(longest) || 1440),
    }),
    onSubmit: async ({ longest, idle }) => {
      const body = { longest_minutes: Number(longest), idle_minutes: Number(idle) };
      await unwrap(engine.PUT('/api/v1/security/identity/limits', { body }));
      onSaved();
    },
  });
  return (
    <Card title="How long a session lasts">
      <Form form={form} submitLabel="Save the times">
        <TextField
          label="At most"
          unit="minutes"
          inputMode="numeric"
          hint="Without a people list, somebody whose account was closed at the login service is out after this time at the latest."
          {...form.field('longest')}
        />
        <TextField
          label="Without any use"
          unit="minutes"
          inputMode="numeric"
          {...form.field('idle')}
        />
      </Form>
    </Card>
  );
}
