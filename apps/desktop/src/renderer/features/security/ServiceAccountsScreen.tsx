/**
 * Service accounts (ADM-3): programs that work in one project without a person. An admin adds one, and the
 * person who answers for it makes its keys. The engine decides what a program may never do.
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
  Form,
  formatDateTime,
  KeyValueList,
  Load,
  Notice,
  NumberField,
  SelectField,
  StatusLabel,
  TextField,
  type Tone,
  useForm,
  useRequest,
} from '@nexgile/ui';
import { useState } from 'react';
import { engine } from '../../app/engine';
import { Choice, people } from './Choice';
import { useProjectNames } from './projects';
import { type Right, useMe } from './rights';
import { SecurityFrame } from './SecurityFrame';
import { dayIn, dayOf, endOfDay, ROLES } from './words';

type Account = Schemas['ServiceAccountView'];
type Key = Schemas['ServiceKeyView'];

/** (proposed) A quarter is long enough to forget nothing, and short enough for a lost key. */
const KEY_DAYS = 90;
const OLD_KEY_DAYS = 7;
/** A role with another right is refused, because a program never approves or manages. */
const FOR_PROGRAMS: readonly Right[] = ['look', 'read_content', 'build', 'review'];

export function ServiceAccountsScreen() {
  const me = useMe();
  const isAdmin = me.can('manage', null);
  const found = useRequest(
    (signal) => unwrap(engine.GET('/api/v1/security/service-accounts', { signal })),
    [],
  );
  const [chosen, setChosen] = useState<string | null>(null);
  return (
    <SecurityFrame active="/security/service-accounts" me={me}>
      <Load state={found} loadingLabel="Loading the service accounts">
        {({ accounts, longest_days }) => {
          const one = accounts.find((it) => it.id === chosen);
          const shared = { isAdmin, longestDays: longest_days, onChanged: found.reload };
          return one ? (
            <One account={one} {...shared} onBack={() => setChosen(null)} />
          ) : (
            <All accounts={accounts} {...shared} onChoose={setChosen} />
          );
        }}
      </Load>
    </SecurityFrame>
  );
}

interface Shared {
  isAdmin: boolean;
  longestDays: number;
  onChanged: () => void;
}

export function stateOf(account: Account): { tone: Tone; words: string } {
  if (account.has_ended) return { tone: 'quiet', words: `Ended on ${dayOf(account.ends_at)}` };
  if (!account.role) return { tone: 'bad', words: 'Its role is gone' };
  if (account.stops_at) return { tone: 'bad', words: 'Needs a new owner' };
  if (!account.keys.some((key) => key.works)) return { tone: 'warn', words: 'No key that works' };
  if (account.is_unused) return { tone: 'warn', words: 'Nobody uses it' };
  return { tone: 'good', words: `Works until ${dayOf(account.ends_at)}` };
}

function State({ account }: { account: Account }) {
  const { tone, words } = stateOf(account);
  return <StatusLabel tone={tone}>{words}</StatusLabel>;
}

const lastUse = (used_at: string | null) => (used_at ? formatDateTime(used_at) : 'Never');

// -- all of them ------------------------------------------------------------------------------------------ //

function All(props: Shared & { accounts: Account[]; onChoose: (id: string) => void }) {
  const { accounts, isAdmin, onChoose } = props;
  const [adding, setAdding] = useState(false);
  const columns: Array<Column<Account>> = [
    { id: 'name', header: 'Name', cell: (row) => row.name, minWidth: 10, grow: 2 },
    { id: 'project', header: 'Project', cell: (row) => row.project, minWidth: 8, grow: 1 },
    { id: 'role', header: 'Role', cell: (row) => row.role_title, minWidth: 6 },
    { id: 'owner', header: 'Owner', cell: (row) => row.owner, minWidth: 8, grow: 1 },
    { id: 'used', header: 'Last use', cell: (row) => lastUse(row.used_at), minWidth: 10 },
    { id: 'state', header: 'State', cell: (row) => <State account={row} />, minWidth: 12 },
    {
      id: 'open',
      header: 'Keys',
      cell: (row) => (
        <Button size="small" aria-label={`Open ${row.name}`} onClick={() => onChoose(row.id)}>
          Open
        </Button>
      ),
      minWidth: 6,
    },
  ];
  return (
    <Card
      title={isAdmin ? 'Service accounts' : 'Service accounts for which you answer'}
      actions={
        isAdmin && (
          <Button icon="add" onClick={() => setAdding(true)}>
            Add a service account
          </Button>
        )
      }
    >
      <div className="nx-stack">
        <p>
          With a service account, a program works in one project without a person. It never approves
          anything, whatever its role is. Each account and each key has an end.
        </p>
        {accounts.map((one) => one.stops_at && <OwnerGone key={one.id} account={one} {...props} />)}
        <DataTable
          label="Service accounts"
          layout="fit"
          rows={accounts}
          rowId={(row) => row.id}
          columns={columns}
          whenEmpty={
            <EmptyState title="There is no service account">
              {isAdmin
                ? 'Add one when a script or another system has to call this server.'
                : 'An admin adds one, and names you as the owner.'}
            </EmptyState>
          }
        />
      </div>
      <Dialog
        open={adding}
        size="large"
        title="Add a service account"
        onClose={() => setAdding(false)}
      >
        <AccountForm {...props} onClose={() => setAdding(false)} />
      </Dialog>
    </Card>
  );
}

function OwnerGone({ account, ...shared }: Shared & { account: Account }) {
  const [changing, setChanging] = useState(false);
  if (!account.stops_at) return null;
  const isLate = Date.parse(account.stops_at) <= Date.now();
  return (
    <Notice tone="bad" title={`“${account.name}” needs a new owner.`}>
      <div className="nx-stack">
        <p>
          {account.owner} cannot sign in any more, has no role in the project, or has been away for
          long. {isLate ? 'So its keys have stopped working.' : 'So nobody answers for it.'}
          {!isLate && ` Its keys stop working on ${dayOf(account.stops_at)}.`}
        </p>
        {shared.isAdmin && (
          <div className="nx-row">
            <Button
              size="small"
              aria-label={`Name a new owner for ${account.name}`}
              onClick={() => setChanging(true)}
            >
              Name a new owner
            </Button>
          </div>
        )}
      </div>
      <Dialog
        open={changing}
        size="large"
        title={`Change “${account.name}”`}
        onClose={() => setChanging(false)}
      >
        <AccountForm {...shared} account={account} onClose={() => setChanging(false)} />
      </Dialog>
    </Notice>
  );
}

function AccountForm(props: Shared & { account?: Account; onClose: () => void }) {
  const { account, longestDays } = props;
  const { all } = useProjectNames();
  const custom = useRequest(
    (signal) => unwrap(engine.GET('/api/v1/security/custom-roles', { signal })),
    [],
  );
  const customRoles = (custom.status === 'ready' ? custom.data : []).filter((one) =>
    one.rights.every((right) => FOR_PROGRAMS.includes(right)),
  );
  // Without another choice, the owner stays. Somebody who has left cannot stay.
  const keepsOwner = account && !account.stops_at;
  const form = useForm({
    initial: {
      name: account?.name ?? '',
      what_for: account?.what_for ?? '',
      project_id: account?.project_id ?? '',
      role: account?.role ?? '',
      owner_id: '',
      last_day: account ? dayIn(0, new Date(account.ends_at)) : dayIn(longestDays - 1),
    },
    validate: (values) => ({
      name: values.name.trim() ? null : 'Enter a name.',
      project_id: values.project_id ? null : 'Choose the project.',
      role: values.role ? null : 'Choose a role.',
      owner_id: values.owner_id || keepsOwner ? null : 'Choose who answers for it.',
      last_day: lastDayProblem(values.last_day, longestDays),
    }),
    onSubmit: async ({ project_id, last_day, owner_id, name, ...rest }) => {
      const body = {
        ...rest,
        name: name.trim(),
        ends_at: endOfDay(last_day),
        owner_id: owner_id || (account?.owner_id ?? ''),
      };
      if (account) {
        const params = { path: { account_id: account.id } };
        await unwrap(
          engine.PUT('/api/v1/security/service-accounts/{account_id}', { params, body }),
        );
      } else {
        await unwrap(
          engine.POST('/api/v1/security/service-accounts', { body: { ...body, project_id } }),
        );
      }
      props.onClose();
      props.onChanged();
    },
  });
  return (
    <Form
      form={form}
      submitLabel={account ? 'Save the change' : 'Add the service account'}
      onCancel={props.onClose}
    >
      <TextField
        label="Name"
        hint="The activity log shows it for everything that the program does."
        maxLength={60}
        {...form.field('name')}
      />
      <TextField label="What for?" optional maxLength={500} {...form.field('what_for')} />
      {account ? (
        <p>It works in the project “{account.project}”. For another project, add another one.</p>
      ) : (
        <SelectField
          label="Project"
          hint="It sees and changes nothing in other projects."
          placeholder="Choose a project"
          options={all.map((one) => ({ value: one.id, label: one.name }))}
          {...form.field('project_id')}
        />
      )}
      <SelectField
        label="Role"
        hint="A builder connects sources, prepares data and trains. A viewer only looks."
        placeholder="Choose a role"
        options={[
          { value: 'viewer', label: ROLES.viewer.title },
          { value: 'builder', label: ROLES.builder.title },
          ...customRoles.map((one) => ({ value: one.key, label: one.title })),
        ]}
        {...form.field('role')}
      />
      {keepsOwner && (
        <p>
          {account.owner} answers for it. To name somebody else, find them here. Otherwise leave
          this empty.
        </p>
      )}
      <Choice label="Owner" find={people} {...form.field('owner_id')} />
      <TextField
        label="Last day"
        type="date"
        hint={`At most ${longestDays} days from now. You can move it later.`}
        {...form.field('last_day')}
      />
    </Form>
  );
}

function lastDayProblem(day: string, longestDays: number): string | null {
  if (!day) return 'Choose the last day.';
  return day < dayIn(0) || day >= dayIn(longestDays)
    ? `Choose a day from today to ${dayOf(endOfDay(dayIn(longestDays - 1)))}.`
    : null;
}

// -- one of them -------------------------------------------------------------------------------------------- //

function One(props: Shared & { account: Account; onBack: () => void }) {
  const { account, isAdmin, onBack, onChanged } = props;
  const [changing, setChanging] = useState(false);
  const [ending, setEnding] = useState(false);
  return (
    <>
      <div className="nx-row">
        <Button onClick={onBack}>Back to all service accounts</Button>
      </div>
      <Card
        title={account.name}
        actions={
          isAdmin && (
            <div className="nx-row">
              <Button onClick={() => setChanging(true)}>Change</Button>
              {!account.has_ended && <Button onClick={() => setEnding(true)}>End it now</Button>}
            </div>
          )
        }
      >
        <div className="nx-stack">
          {account.stops_at && <OwnerGone {...props} />}
          <KeyValueList
            items={[
              { label: 'State', value: <State account={account} /> },
              { label: 'What for', value: account.what_for || 'Nobody wrote it down' },
              { label: 'Project', value: account.project },
              { label: 'Role', value: account.role_title },
              { label: 'Owner', value: account.owner },
              { label: 'Last day', value: dayOf(account.ends_at) },
              { label: 'Last use', value: lastUse(account.used_at) },
              {
                label: 'Added',
                value: `${formatDateTime(account.made_at)}, ${account.made_by}`,
              },
            ]}
          />
        </div>
      </Card>
      <Keys {...props} />
      <Dialog
        open={changing}
        size="large"
        title={`Change “${account.name}”`}
        onClose={() => setChanging(false)}
      >
        <AccountForm {...props} onClose={() => setChanging(false)} />
      </Dialog>
      <ConfirmDialog
        open={ending}
        title={`End “${account.name}” now?`}
        confirmLabel="End it now"
        onClose={() => setEnding(false)}
        onConfirm={async () => {
          const params = { path: { account_id: account.id } };
          await unwrap(
            engine.POST('/api/v1/security/service-accounts/{account_id}/end', { params }),
          );
          setEnding(false);
          onChanged();
        }}
      >
        All its keys stop working at once. What the program made stays, and so does its name in the
        activity log.
      </ConfirmDialog>
    </>
  );
}

function keyState(key: Key): { tone: Tone; words: string } {
  if (key.taken_back) return { tone: 'quiet', words: 'Taken back' };
  if (!key.works) return { tone: 'quiet', words: `Ended on ${dayOf(key.ends_at)}` };
  return { tone: 'good', words: `Works until ${formatDateTime(key.ends_at)}` };
}

function Keys({ account, isAdmin, onChanged }: Shared & { account: Account }) {
  const [making, setMaking] = useState<{ replaces: Key | null } | null>(null);
  const [made, setMade] = useState<string | null>(null);
  const [taking, setTaking] = useState<Key | null>(null);
  const mayMake = account.is_mine || isAdmin;
  const columns: Array<Column<Key>> = [
    { id: 'ending', header: 'Key', cell: (row) => `…${row.ending}`, minWidth: 6 },
    {
      id: 'state',
      header: 'State',
      cell: (row) => <StatusLabel tone={keyState(row).tone}>{keyState(row).words}</StatusLabel>,
      minWidth: 14,
      grow: 1,
    },
    { id: 'used', header: 'Last use', cell: (row) => lastUse(row.used_at), minWidth: 10 },
    {
      id: 'made',
      header: 'Made',
      cell: (row) => `${formatDateTime(row.made_at)}, ${row.made_by}`,
      minWidth: 11,
      grow: 1,
    },
    {
      id: 'change',
      header: 'Change',
      cell: (row) =>
        row.works && (
          <div className="nx-row">
            <Button
              size="small"
              aria-label={`Replace the key …${row.ending}`}
              onClick={() => setMaking({ replaces: row })}
            >
              Replace
            </Button>
            <Button
              size="small"
              aria-label={`Take back the key …${row.ending}`}
              onClick={() => setTaking(row)}
            >
              Take back
            </Button>
          </div>
        ),
      minWidth: 13,
    },
  ];
  return (
    <Card
      title="Keys"
      actions={
        mayMake && (
          <Button
            icon="add"
            blockedReason={account.has_ended ? 'This service account has ended.' : null}
            onClick={() => setMaking({ replaces: null })}
          >
            Make a key
          </Button>
        )
      }
    >
      <div className="nx-stack">
        <p>
          The program sends a key with each request, as “Authorization: Bearer” and the key. Replace
          a key before its end: then the old one goes on for some days, and the program has no
          break.
        </p>
        <DataTable
          label="Keys"
          layout="fit"
          rows={account.keys}
          rowId={(row) => row.id}
          columns={columns}
          whenEmpty={
            <EmptyState title="There is no key yet">
              The program cannot come in without one. The owner makes it.
            </EmptyState>
          }
        />
      </div>
      <Dialog
        open={making !== null}
        title={making?.replaces ? `Replace the key …${making.replaces.ending}` : 'Make a key'}
        onClose={() => setMaking(null)}
      >
        {making && (
          <KeyForm
            account={account}
            replaces={making.replaces}
            onCancel={() => setMaking(null)}
            onMade={(token) => {
              setMaking(null);
              setMade(token);
              onChanged();
            }}
          />
        )}
      </Dialog>
      <Dialog open={made !== null} title="The new key" onClose={() => setMade(null)}>
        <div className="nx-stack">
          <Notice tone="warn" title="Copy it now. It is not shown again.">
            Whoever has this key can do what the program may do. Keep it in a vault or in the secret
            store of the program, and never in a file with code.
          </Notice>
          <CodeView label="Key of the service account" text={made ?? ''} />
        </div>
      </Dialog>
      <ConfirmDialog
        open={taking !== null}
        title={`Take back the key …${taking?.ending ?? ''}?`}
        confirmLabel="Take it back"
        onClose={() => setTaking(null)}
        onConfirm={async () => {
          if (!taking) return;
          const params = { path: { account_id: account.id, key_id: taking.id } };
          await unwrap(
            engine.DELETE('/api/v1/security/service-accounts/{account_id}/keys/{key_id}', {
              params,
            }),
          );
          setTaking(null);
          onChanged();
        }}
      >
        It stops working at once. A program that still uses it is refused, and the activity log says
        so.
      </ConfirmDialog>
    </Card>
  );
}

function KeyForm(props: {
  account: Account;
  replaces: Key | null;
  onCancel: () => void;
  onMade: (token: string) => void;
}) {
  const { account, replaces } = props;
  const last = dayIn(0, new Date(account.ends_at));
  const endsBefore = last < dayIn(KEY_DAYS);
  const form = useForm({
    initial: { last_day: endsBefore ? last : dayIn(KEY_DAYS), old_days: String(OLD_KEY_DAYS) },
    validate: ({ last_day, old_days }) => ({
      last_day:
        last_day && last_day >= dayIn(0) && last_day <= last
          ? null
          : `Choose a day from today to ${dayOf(account.ends_at)}, when the service account ends.`,
      old_days:
        !replaces || (/^\d+$/.test(old_days.trim()) && Number(old_days) <= 30)
          ? null
          : 'Enter a whole number from 0 to 30.',
    }),
    onSubmit: async ({ last_day, old_days }) => {
      const end = endOfDay(last_day);
      // On the last day of the account, the key ends together with it.
      const ends_at = Date.parse(end) < Date.parse(account.ends_at) ? end : account.ends_at;
      const path = { account_id: account.id };
      const made = replaces
        ? await unwrap(
            engine.POST('/api/v1/security/service-accounts/{account_id}/keys/{key_id}/replace', {
              params: { path: { ...path, key_id: replaces.id } },
              body: { ends_at, old_stops_in_days: Number(old_days) },
            }),
          )
        : await unwrap(
            engine.POST('/api/v1/security/service-accounts/{account_id}/keys', {
              params: { path },
              body: { ends_at },
            }),
          );
      props.onMade(made.token);
    },
  });
  return (
    <Form
      form={form}
      submitLabel={replaces ? 'Make the new key' : 'Make the key'}
      onCancel={props.onCancel}
    >
      <TextField
        label="Last day of the key"
        type="date"
        hint="There is no key without an end."
        {...form.field('last_day')}
      />
      {replaces && (
        <NumberField
          label="The old key goes on for"
          unit="days"
          hint="Long enough to give the program the new one. With 0, the old key stops now."
          {...form.field('old_days')}
        />
      )}
    </Form>
  );
}
