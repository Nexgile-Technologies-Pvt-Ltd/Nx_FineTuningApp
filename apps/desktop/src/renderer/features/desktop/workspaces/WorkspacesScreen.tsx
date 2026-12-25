/** The workspaces of this computer: open, create, rename, move, and take off the list. */
import { unwrap } from '@nexgile/api-client';
import {
  Button,
  type Column,
  ConfirmDialog,
  DataTable,
  Dialog,
  ErrorState,
  Form,
  formatDateTime,
  Load,
  MenuButton,
  PageHeader,
  StatusLabel,
  TextField,
  useForm,
  useRequest,
} from '@nexgile/ui';
import { useState } from 'react';
import { engine } from '../here';
import { RestoreButton } from '../backup/Restore';
import { forgetFolder, MoveForm, openFolder } from './NoWorkspace';
import { NewWorkspaceForm } from './NewWorkspaceForm';
import {
  canChooseFolders,
  chooseFolder,
  isKnown,
  type Known,
  listWorkspaces,
  openWorkspace,
  placeOf,
  type Workspace,
} from './requests';
import { useAction } from './useAction';
import { ServersCard } from '../servers/ServersCard';
import { currentOf, servers, useServers } from '../servers/servers';

type Task =
  | { kind: 'create' }
  | { kind: 'rename' | 'move'; workspace: Known }
  | { kind: 'forget'; workspace: Workspace };

/** Another workspace has other projects, modules and jobs, so every screen starts from nothing. */
export function startAgain(): void {
  window.location.hash = '#/';
  window.location.reload();
}

export function WorkspacesScreen() {
  const list = useRequest(listWorkspaces, []);
  const [task, setTask] = useState<Task | null>(null);
  const opening = useAction(startAgain);
  const isOnServer = currentOf(useServers()) !== null;
  const close = () => setTask(null);
  const changed = () => {
    close();
    list.reload();
  };

  const columns: Column<Workspace>[] = [
    {
      id: 'name',
      header: 'Name',
      minWidth: 12,
      cell: (one) => (
        <span dir="auto">
          {one.name ?? 'Not found'}{' '}
          {one.is_open && !isOnServer && <StatusLabel tone="good">Open now</StatusLabel>}
          {!isKnown(one) && <StatusLabel tone="warn">Folder is missing</StatusLabel>}
        </span>
      ),
    },
    {
      id: 'folder',
      header: 'Folder',
      minWidth: 16,
      grow: 2,
      cell: (one) => <span dir="ltr">{one.folder}</span>,
    },
    {
      id: 'created',
      header: 'Created',
      minWidth: 10,
      cell: (one) => formatDateTime(one.created_at),
    },
    {
      id: 'actions',
      header: 'Actions',
      minWidth: 12,
      cell: (one) => (
        <div className="nx-row">
          {isKnown(one) ? (
            (!one.is_open || isOnServer) && (
              <Button
                size="small"
                busy={opening.busy === one.id}
                onClick={() =>
                  // The app loads the window again by itself when it comes back from a server.
                  one.is_open
                    ? void servers()?.use(null)
                    : void opening.run(one.id, () => openWorkspace(one.id))
                }
              >
                Open
              </Button>
            )
          ) : (
            <Button
              size="small"
              busy={opening.busy === one.folder}
              blockedReason={canChooseFolders() ? null : 'Folders can be chosen only in the app.'}
              onClick={() =>
                void opening.run(one.folder, async () => {
                  const chosen = await chooseFolder('Where is the workspace now?');
                  if (!chosen) return false;
                  await openFolder(placeOf(chosen));
                  await forgetFolder(one.folder);
                  return true;
                })
              }
            >
              Find it
            </Button>
          )}
          <MenuButton
            size="small"
            label="More"
            items={[
              ...(isKnown(one)
                ? [
                    {
                      label: 'Rename',
                      onSelect: () => setTask({ kind: 'rename', workspace: one }),
                    },
                    {
                      label: 'Move to another folder',
                      onSelect: () => setTask({ kind: 'move', workspace: one }),
                    },
                  ]
                : []),
              {
                label: 'Take off this list',
                onSelect: () => setTask({ kind: 'forget', workspace: one }),
                blockedReason: one.is_open ? 'It is open now. Open another one first.' : null,
              },
            ]}
          />
        </div>
      ),
    },
  ];

  return (
    <>
      <PageHeader
        title="Workspaces"
        actions={
          <>
            {canChooseFolders() && (
              <Button
                icon="folder"
                busy={opening.busy === 'folder'}
                onClick={() =>
                  void opening.run('folder', async () => {
                    const chosen = await chooseFolder('Choose the folder of the workspace');
                    if (!chosen) return false;
                    return openFolder(placeOf(chosen));
                  })
                }
              >
                Open a folder
              </Button>
            )}
            <RestoreButton onRestored={startAgain} />
            <Button icon="add" variant="primary" onClick={() => setTask({ kind: 'create' })}>
              Create workspace
            </Button>
          </>
        }
      >
        Each workspace has its own projects, documents and models. They all stay on this computer.
      </PageHeader>
      {opening.problem && <ErrorState problem={opening.problem} compact />}
      <Load state={list} loadingLabel="Looking for your workspaces">
        {(all) => (
          <DataTable
            label="Workspaces on this computer"
            layout="fit"
            columns={columns}
            rows={all}
            rowId={(one) => one.folder}
          />
        )}
      </Load>
      <ServersCard />
      <Dialog open={task?.kind === 'create'} title="New workspace" onClose={close}>
        <NewWorkspaceForm submitLabel="Create and open" onCreated={startAgain} onCancel={close} />
      </Dialog>
      {task?.kind === 'rename' && (
        <Dialog open title={`Rename “${task.workspace.name}”`} onClose={close}>
          <RenameForm
            workspace={task.workspace}
            onRenamed={startAgainIfOpen(task, changed)}
            onCancel={close}
          />
        </Dialog>
      )}
      {task?.kind === 'move' && (
        <Dialog open title={`Move “${task.workspace.name}”`} onClose={close}>
          <p>
            The app copies all files to the new folder and checks the copy. The old folder stays,
            with “moved” in its name, until you delete it.
          </p>
          <MoveForm workspace={task.workspace} onMoved={startAgain} onCancel={close} />
        </Dialog>
      )}
      {task?.kind === 'forget' && (
        <ConfirmDialog
          open
          title={`Take “${task.workspace.name ?? task.workspace.folder}” off the list?`}
          confirmLabel="Take off the list"
          onConfirm={async () => {
            await forgetFolder(task.workspace.folder);
            changed();
          }}
          onClose={close}
        >
          <p>
            Its files stay where they are. You can open the folder again at any time with “Open a
            folder”.
          </p>
        </ConfirmDialog>
      )}
    </>
  );
}

/** The name of the open workspace also stands in the top bar. */
const startAgainIfOpen = (task: { workspace: Known }, otherwise: () => void) =>
  task.workspace.is_open ? startAgain : otherwise;

function RenameForm(props: { workspace: Known; onRenamed: () => void; onCancel: () => void }) {
  const { workspace, onRenamed, onCancel } = props;
  const form = useForm({
    initial: { name: workspace.name },
    validate: (values) => ({ name: values.name.trim() ? null : 'Enter a name.' }),
    onSubmit: async (values) => {
      await unwrap(
        engine.PATCH('/api/v1/core/workspaces/{workspace_id}', {
          params: { path: { workspace_id: workspace.id } },
          body: { name: values.name.trim() },
        }),
      );
      onRenamed();
    },
  });
  return (
    <Form form={form} submitLabel="Rename" onCancel={onCancel}>
      <TextField
        label="Name"
        hint="The folder keeps its name."
        maxLength={100}
        autoComplete="off"
        {...form.field('name')}
      />
    </Form>
  );
}
