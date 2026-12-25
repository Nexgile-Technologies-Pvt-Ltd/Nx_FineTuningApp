/** What may this person do, and why? With the custom roles, for the few companies that need them. */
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
  formatDateTime,
  Load,
  Notice,
  type Problem,
  SearchField,
  StatusLabel,
  toProblem,
  useRequest,
} from '@nexgile/ui';
import { useDeferredValue, useState } from 'react';
import { engine } from '../../app/engine';
import { CustomRoles } from './CustomRoles';
import { useProjectNames } from './projects';
import { useMe } from './rights';
import { SecurityFrame } from './SecurityFrame';

type Person = Schemas['PersonView'];
type Access = Schemas['AccessView'];

export function PeopleScreen() {
  return (
    <SecurityFrame active="/security/people" me={useMe()}>
      <People />
      <CustomRoles />
    </SecurityFrame>
  );
}

function People() {
  const [search, setSearch] = useState('');
  const wanted = useDeferredValue(search);
  const people = useRequest(
    (signal) =>
      unwrap(
        engine.GET('/api/v1/security/people', { params: { query: { search: wanted } }, signal }),
      ),
    [wanted],
  );
  const [chosen, setChosen] = useState<Person | null>(null);
  const columns: Array<Column<Person>> = [
    {
      id: 'name',
      header: 'Name',
      cell: (row) => (row.is_shared ? `${row.name} (shared account)` : row.name),
      minWidth: 10,
      grow: 2,
    },
    { id: 'email', header: 'Email address', cell: (row) => row.email ?? '', minWidth: 12, grow: 2 },
    {
      id: 'seen',
      header: 'Last sign-in',
      cell: (row) => (row.signed_in_at ? formatDateTime(row.signed_in_at) : 'Never'),
      minWidth: 10,
    },
    {
      id: 'why',
      header: 'What may they do?',
      cell: (row) => (
        <Button size="small" aria-label={`Rights of ${row.name}`} onClick={() => setChosen(row)}>
          Rights
        </Button>
      ),
      minWidth: 10,
    },
  ];
  return (
    <Card title="People">
      <div className="nx-stack">
        <SearchField
          label="Search for a person"
          placeholder="Name or email address"
          value={search}
          onChange={setSearch}
        />
        <Load state={people} loadingLabel="Loading the people">
          {(found) => (
            <div className="nx-stack">
              {found.waiting.map((one) => (
                <Waiting key={one.id} person={one} onDone={people.reload} />
              ))}
              <DataTable
                label="People"
                layout="fit"
                rows={found.people}
                rowId={(row) => row.id}
                columns={columns}
                whenEmpty={
                  <EmptyState title="Nobody found">
                    The list has everybody who signed in once, and everybody whom a login service
                    has sent.
                  </EmptyState>
                }
              />
              {found.there_are_more && (
                <p>There are more people. Search for a name to find the others.</p>
              )}
            </div>
          )}
        </Load>
      </div>
      <Dialog
        open={chosen !== null}
        size="large"
        title={`What may ${chosen?.name ?? ''} do, and why?`}
        onClose={() => setChosen(null)}
      >
        {chosen && <Rights person={chosen} />}
      </Dialog>
    </Card>
  );
}

function Waiting({ person, onDone }: { person: Person; onDone: () => void }) {
  const [asking, setAsking] = useState(false);
  return (
    <Notice
      tone="warn"
      title={`${person.name} was switched off once, and waits to be let in again.`}
    >
      <div className="nx-stack">
        <p>
          The login service has switched this person on again. Their earlier roles do not come back
          by themselves.
        </p>
        <div className="nx-row">
          <Button size="small" onClick={() => setAsking(true)}>
            Let {person.name} in
          </Button>
        </div>
      </div>
      <ConfirmDialog
        open={asking}
        title={`Let ${person.name} in again?`}
        confirmLabel="Let them in"
        onClose={() => setAsking(false)}
        onConfirm={async () => {
          const path = {
            provider_id: person.provider_id,
            synced_person_id: person.listed_id ?? person.id,
          };
          await unwrap(
            engine.POST(
              '/api/v1/security/identity/providers/{provider_id}/people-list/people/{synced_person_id}/access',
              { params: { path } },
            ),
          );
          setAsking(false);
          onDone();
        }}
      >
        They get the roles of the groups that they are in today.
      </ConfirmDialog>
    </Notice>
  );
}

function Rights({ person }: { person: Person }) {
  const access = useRequest(
    (signal) =>
      unwrap(
        engine.GET('/api/v1/security/people/{person_id}/access', {
          params: { path: { person_id: person.id } },
          signal,
        }),
      ),
    [person.id],
  );
  return (
    <Load state={access} loadingLabel="Working out the rights">
      {(found) => <RightsOf access={found} onChanged={access.reload} />}
    </Load>
  );
}

function RightsOf({ access, onChanged }: { access: Access; onChanged: () => void }) {
  const { nameOf } = useProjectNames();
  const [problem, setProblem] = useState<Problem | null>(null);
  const where = (one: { everywhere: boolean; project_ids: string[] }, none: string) =>
    one.everywhere ? 'All projects' : one.project_ids.map(nameOf).join(', ') || none;

  async function signOut() {
    setProblem(null);
    try {
      const params = { path: { person_id: access.person.id } };
      await unwrap(engine.DELETE('/api/v1/security/people/{person_id}/sessions', { params }));
      onChanged();
    } catch (error) {
      setProblem(toProblem(error));
    }
  }

  async function markAsShared(isShared: boolean) {
    setProblem(null);
    try {
      const params = { path: { person_id: access.person.id } };
      await unwrap(
        engine.PUT('/api/v1/security/people/{person_id}/shared', {
          params,
          body: { is_shared: isShared },
        }),
      );
      onChanged();
    } catch (error) {
      setProblem(toProblem(error));
    }
  }

  return (
    <div className="nx-stack">
      {access.refusal && (
        <Notice tone="warn" title="They cannot come in.">
          {access.refusal_text}
        </Notice>
      )}
      <p>
        {access.groups.length > 0
          ? `Their groups: ${access.groups.join(', ')}. `
          : 'No group is known. '}
        {access.groups_at
          ? `The login service said so at the sign-in on ${formatDateTime(access.groups_at)}, and it may be different today.`
          : 'This is what the login service last sent.'}
      </p>
      <DataTable
        label="Why: the roles"
        layout="fit"
        rows={access.reasons}
        rowId={(row) => `${row.group} ${row.role} ${row.project_ids.join()}`}
        columns={[
          { id: 'group', header: 'Because of the group', cell: (row) => row.group, grow: 2 },
          { id: 'role', header: 'they have the role', cell: (row) => row.role_title },
          {
            id: 'where',
            header: 'in',
            cell: (row) => where(row, 'No project fits its limits'),
            grow: 2,
          },
        ]}
        whenEmpty={<EmptyState title="None of their groups has a role" />}
      />
      <DataTable
        label="What they may do"
        layout="fit"
        rows={access.rights}
        rowId={(row) => row.right}
        columns={[
          { id: 'right', header: 'What', cell: (row) => row.title, grow: 3 },
          {
            id: 'may',
            header: 'Allowed',
            cell: (row) =>
              row.everywhere || row.project_ids.length > 0 ? (
                <StatusLabel tone="good">Yes</StatusLabel>
              ) : (
                <StatusLabel tone="quiet">No</StatusLabel>
              ),
          },
          { id: 'where', header: 'Where', cell: (row) => where(row, ''), grow: 2 },
        ]}
      />
      <p>Nobody approves their own work, whatever their roles are.</p>
      {access.person.signed_in_at && (
        <CheckboxField
          label="Several people use this account"
          hint="The app then does not take it for one person, for example as the second person who approves a model."
          checked={access.person.is_shared}
          onChange={(isShared) => void markAsShared(isShared)}
        />
      )}
      {problem && <ErrorState problem={problem} compact />}
      <div className="nx-row">
        <Button
          blockedReason={access.session_count > 0 ? null : 'They are not signed in now.'}
          onClick={() => void signOut()}
        >
          Sign them out everywhere
        </Button>
      </div>
    </div>
  );
}
