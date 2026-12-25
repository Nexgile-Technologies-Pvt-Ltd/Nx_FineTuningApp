/** The team servers of the open workspace: work there, sign in and out, add and remove. */
import {
  Button,
  Card,
  type Column,
  ConfirmDialog,
  DataTable,
  Dialog,
  EmptyState,
  formatDateTime,
  MenuButton,
  StatusLabel,
} from '@nexgile/ui';
import { useState } from 'react';
import type { ManagedSetting, TeamServer } from '../../../../preload/contract';
import { useManaged } from '../organisation/managed';
import { AddServer } from './AddServer';
import { servers, useServers, resultOf } from './servers';

type Task = { kind: 'add' } | { kind: 'sign-out' | 'remove'; server: TeamServer };

export function ServersCard() {
  const state = useServers();
  const managed = useManaged()('TeamServer');
  const [task, setTask] = useState<Task | null>(null);
  if (!state) return null;
  const close = () => setTask(null);
  const add = !managed && (
    <Button icon="add" onClick={() => setTask({ kind: 'add' })}>
      Add a team server
    </Button>
  );

  const columns: Column<TeamServer>[] = [
    {
      id: 'name',
      header: 'Name',
      minWidth: 10,
      cell: (one) => (
        <span dir="auto">
          {one.name} {one.id === state.current && <StatusLabel tone="good">Open now</StatusLabel>}
        </span>
      ),
    },
    {
      id: 'address',
      header: 'Address',
      minWidth: 14,
      cell: (one) => (
        <>
          <span dir="ltr">{one.address}</span>{' '}
          {one.isManaged && <StatusLabel tone="quiet">Set by your organisation</StatusLabel>}
        </>
      ),
    },
    { id: 'person', header: 'Signed in', minWidth: 12, cell: signedIn },
    {
      id: 'actions',
      header: 'Actions',
      minWidth: 12,
      cell: (one) => (
        <div className="nx-row">
          {!one.isSignedIn ? (
            <Button size="small" onClick={() => void servers()?.signIn(one.id)}>
              Sign in
            </Button>
          ) : (
            one.id !== state.current && (
              <Button size="small" onClick={() => void servers()?.use(one.id)}>
                Open
              </Button>
            )
          )}
          <MenuButton
            size="small"
            label="More"
            items={[
              {
                label: 'Sign out',
                blockedReason: one.isSignedIn ? null : 'Nobody is signed in there.',
                onSelect: () => setTask({ kind: 'sign-out', server: one }),
              },
              {
                label: 'Remove',
                blockedReason: one.isManaged ? 'Your organisation has set it.' : null,
                onSelect: () => setTask({ kind: 'remove', server: one }),
              },
            ]}
          />
        </div>
      ),
    },
  ];

  return (
    <Card title="Team servers" actions={state.servers.length > 0 && add}>
      {state.servers.length === 0 ? (
        <EmptyState title="No team server yet" action={add}>
          {why(managed)}
        </EmptyState>
      ) : (
        <DataTable
          label="Team servers"
          layout="fit"
          columns={columns}
          rows={state.servers}
          rowId={(one) => one.id}
        />
      )}
      <Dialog open={task?.kind === 'add'} title="Add a team server" onClose={close}>
        <AddServer
          onCancel={close}
          onAdded={(id) => {
            close();
            void servers()?.signIn(id);
          }}
        />
      </Dialog>
      {task?.kind === 'sign-out' && (
        <ConfirmDialog
          open
          title={`Sign out of “${task.server.name}”?`}
          confirmLabel="Sign out"
          onConfirm={async () => void (await resultOf(servers()?.signOut(task.server.id)))}
          onClose={close}
        >
          <Leaving server={task.server} />
        </ConfirmDialog>
      )}
      {task?.kind === 'remove' && (
        <ConfirmDialog
          open
          title={`Remove “${task.server.name}” from the list?`}
          confirmLabel="Remove"
          onConfirm={async () => void (await resultOf(servers()?.remove(task.server.id)))}
          onClose={close}
        >
          <Leaving server={task.server} />
          <p>Nothing on the server changes. You can add it again at any time.</p>
        </ConfirmDialog>
      )}
    </Card>
  );
}

function why(managed: ManagedSetting | null): string {
  if (managed?.value === '') return 'Your organisation has set that this app uses none.';
  if (managed)
    return `Your organisation has set ${managed.value}. It is here once a workspace is open.`;
  return 'On a team server, you work with others on the same projects. You need its address and a login of your company. Everything in your own workspaces stays on this computer.';
}

function signedIn({ isSignedIn, person, endsAt }: TeamServer) {
  if (!isSignedIn) return <StatusLabel tone="quiet">Not signed in</StatusLabel>;
  return (
    <span>
      <span dir="auto">{person ?? 'With the key of the server'}</span>
      {endsAt && <span className="nx-hint"> until {formatDateTime(endsAt)}</span>}
    </span>
  );
}

function Leaving({ server }: { server: TeamServer }) {
  return (
    <p>
      The app removes your sign-in from this computer, and the pages that it keeps for the time
      without a connection.
      {server.isSignedIn &&
        server.endsAt &&
        ` If the server does not answer now, your session there ends by itself at the latest on ${formatDateTime(server.endsAt)}.`}
    </p>
  );
}
