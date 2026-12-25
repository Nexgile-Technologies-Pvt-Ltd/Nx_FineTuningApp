/** What stands in place of all screens while no workspace is open. */
import { unwrap } from '@nexgile/api-client';
import {
  Button,
  Card,
  ErrorState,
  Form,
  Load,
  LoadingState,
  TextField,
  useForm,
  useRequest,
} from '@nexgile/ui';
import { type ReactNode, useState } from 'react';
import { engine } from '../../../app/engine';
import { RestoreButton } from '../backup/Restore';
import { ComputerCheck } from './ComputerCheck';
import { FolderChoice, useFolderCheck } from './FolderChoice';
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

interface Props {
  onSolved: () => void;
}

/** The first start, or no workspace is open because the user closed the last one. */
export function NoWorkspace({ onSolved }: Props) {
  // Stays, so that the list, which is not empty any more, does not end the first steps.
  const [created, setCreated] = useState(false);
  if (created) return <Checked onSolved={onSolved} />;
  return (
    <WithList>
      {(all) =>
        all.length === 0 ? (
          <Page title="Welcome to Nx FineTuningApp">
            <p>
              A workspace holds your projects, documents, models and results. It stays on this
              computer, and works without a connection.
            </p>
            <Card title="Create your first workspace">
              <NewWorkspaceForm
                name="My workspace"
                submitLabel="Create workspace"
                onCreated={() => setCreated(true)}
              />
            </Card>
            <div className="nx-row">
              <OpenFolder onSolved={onSolved} label="Open a workspace that you have already" />
              <RestoreButton onRestored={onSolved} />
            </div>
          </Page>
        ) : (
          <Page title="Choose a workspace">
            <Others workspaces={all.filter(isKnown)} onSolved={onSolved} />
          </Page>
        )
      }
    </WithList>
  );
}

function Checked({ onSolved }: Props) {
  return (
    <Page title="Your workspace is ready">
      <ComputerCheck />
      <div>
        <Button variant="primary" onClick={onSolved}>
          Start working
        </Button>
      </div>
    </Page>
  );
}

/** Somebody renamed or moved the folder by hand, or its disk is not connected. */
export function MissingWorkspace({ onSolved }: Props) {
  const action = useAction(onSolved);
  return (
    <WithList>
      {(all) => {
        // The engine puts the one that it tried to open first.
        const lost = all.find((one) => !isKnown(one));
        const choose = async () => {
          const chosen = await chooseFolder('Where is the workspace now?');
          if (!chosen) return false;
          await openFolder(placeOf(chosen));
          if (lost) await forgetFolder(lost.folder);
          return true;
        };
        return (
          <Page title="Where is your workspace now?">
            {lost && (
              <Card title="This folder cannot be found">
                <p dir="ltr">{lost.folder}</p>
                <p>
                  Did you rename or move it? Then choose the folder where it is now. If it is on a
                  disk that is not connected, connect it and try again. The app has deleted nothing.
                </p>
                {action.problem && <ErrorState problem={action.problem} compact />}
                <div className="nx-row">
                  {canChooseFolders() && (
                    <Button
                      icon="folder"
                      variant="primary"
                      busy={action.busy === 'choose'}
                      onClick={() => void action.run('choose', choose)}
                    >
                      Choose the folder
                    </Button>
                  )}
                  <Button
                    icon="refresh"
                    busy={action.busy === 'again'}
                    onClick={() => void action.run('again', () => openFolder(lost.folder))}
                  >
                    Try again
                  </Button>
                </div>
              </Card>
            )}
            <Others workspaces={all.filter(isKnown)} onSolved={onSolved} />
          </Page>
        );
      }}
    </WithList>
  );
}

/** Somebody put the folder into OneDrive or on a network drive. */
export function UnsafeWorkspace({ onSolved }: Props) {
  return (
    <WithList>
      {([last, ...others]) => (
        <Page title="Your workspace is in a folder that is not safe">
          {last && isKnown(last) && (
            <Card title={last.name}>
              <p dir="ltr">{last.folder}</p>
              <p>
                This folder is on a network drive, or another program keeps it in sync. Both can
                damage a workspace while the app writes to it. Move it to a folder on a disk of this
                computer. The old folder stays until you delete it.
              </p>
              <MoveForm workspace={last} onMoved={onSolved} />
            </Card>
          )}
          <Others workspaces={others.filter(isKnown)} onSolved={onSolved} />
        </Page>
      )}
    </WithList>
  );
}

interface MoveProps {
  workspace: Known;
  onMoved: () => void | Promise<void>;
  onCancel?: () => void;
}

/** The app has a folder chooser. A browser has none, so there the user types the path. */
export const MoveForm = (props: MoveProps) =>
  canChooseFolders() ? <MoveToChosen {...props} /> : <MoveToTyped {...props} />;

async function move({ id }: Known, folder: string) {
  await unwrap(
    engine.POST('/api/v1/core/workspaces/{workspace_id}/move', {
      params: { path: { workspace_id: id } },
      body: { folder },
    }),
  );
  await openWorkspace(id);
}

function MoveToChosen({ workspace, onMoved, onCancel }: MoveProps) {
  const check = useFolderCheck(workspace.name);
  const form = useForm({
    initial: {},
    onSubmit: async () => {
      if (!check.folder) return;
      await move(workspace, placeOf(check.folder, workspace.name));
      await onMoved();
    },
  });
  return (
    <Form
      form={form}
      submitLabel="Move the workspace"
      blockedReason={check.blocked}
      {...(onCancel && { onCancel })}
    >
      <FolderChoice check={check} title="Where should the workspace go?" />
      {form.busy && <LoadingState label="Copying all files, then checking them" />}
    </Form>
  );
}

function MoveToTyped({ workspace, onMoved, onCancel }: MoveProps) {
  const form = useForm({
    initial: { folder: '' },
    validate: ({ folder }) => ({ folder: folder.trim() ? null : 'Enter the new folder.' }),
    onSubmit: async ({ folder }) => {
      await move(workspace, folder.trim());
      await onMoved();
    },
  });
  return (
    <Form form={form} submitLabel="Move the workspace" {...(onCancel && { onCancel })}>
      <TextField
        label="New folder"
        hint="The full path of an empty or new folder on the computer where the engine runs."
        dir="ltr"
        autoComplete="off"
        {...form.field('folder')}
      />
      {form.busy && <LoadingState label="Copying all files, then checking them" />}
    </Form>
  );
}

function Others(props: { workspaces: readonly Known[]; onSolved: () => void }) {
  const { workspaces, onSolved } = props;
  const action = useAction(onSolved);
  const [creating, setCreating] = useState(false);
  return (
    <>
      {workspaces.length > 0 && (
        <Card title="Workspaces on this computer">
          <ul className="desktop-list">
            {workspaces.map((one) => (
              <li key={one.id} className="nx-row">
                <Button
                  busy={action.busy === one.id}
                  onClick={() => void action.run(one.id, () => openWorkspace(one.id))}
                >
                  Open “{one.name}”
                </Button>
                <span className="nx-hint" dir="ltr">
                  {one.folder}
                </span>
              </li>
            ))}
          </ul>
          {action.problem && <ErrorState problem={action.problem} compact />}
        </Card>
      )}
      {creating ? (
        <Card title="New workspace">
          <NewWorkspaceForm
            submitLabel="Create workspace"
            onCreated={onSolved}
            onCancel={() => setCreating(false)}
          />
        </Card>
      ) : (
        <div className="nx-row">
          <Button icon="add" onClick={() => setCreating(true)}>
            Create a new workspace
          </Button>
          <OpenFolder onSolved={onSolved} label="Open a workspace in another folder" />
          <RestoreButton onRestored={onSolved} />
        </div>
      )}
    </>
  );
}

function OpenFolder(props: { label: string; onSolved: () => void }) {
  const action = useAction(props.onSolved);
  if (!canChooseFolders()) return null;
  return (
    <div className="nx-stack">
      <div>
        <Button
          icon="folder"
          busy={action.busy !== null}
          onClick={() =>
            void action.run('open', async () => {
              const chosen = await chooseFolder('Choose the folder of the workspace');
              if (!chosen) return false;
              return openFolder(placeOf(chosen));
            })
          }
        >
          {props.label}
        </Button>
      </div>
      {action.problem && <ErrorState problem={action.problem} compact />}
    </div>
  );
}

export const openFolder = (folder: string) =>
  unwrap(engine.POST('/api/v1/core/workspaces/open-folder', { body: { folder } }));

export const forgetFolder = (folder: string) =>
  unwrap(engine.POST('/api/v1/core/workspaces/forget-folder', { body: { folder } }));

function WithList(props: { children: (all: readonly Workspace[]) => ReactNode }) {
  const list = useRequest(listWorkspaces, []);
  if (list.status === 'ready') return props.children(list.data);
  return (
    <main className="app-start">
      <Load state={list} loadingLabel="Looking for your workspaces">
        {() => null}
      </Load>
    </main>
  );
}

function Page(props: { title: string; children: ReactNode }) {
  return (
    <main className="app-start">
      <div className="nx-stack">
        <h1 tabIndex={-1}>{props.title}</h1>
        {props.children}
      </div>
    </main>
  );
}
