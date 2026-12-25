/**
 * Shown instead of the screens when no workspace is open. A module can bring a
 * screen of its own for a code (`problemScreens` in feature.ts).
 */
import { type Schemas, unwrap } from '@nexgile/api-client';
import {
  Button,
  Card,
  ConfirmDialog,
  ErrorState,
  Form,
  formatDateTime,
  Load,
  type Problem,
  TextField,
  toProblem,
  useForm,
  useRequest,
} from '@nexgile/ui';
import { useState } from 'react';
import { engine } from './engine';

type Workspace = Schemas['WorkspaceInfo'];
type Known = Workspace & { id: string };

export function WorkspaceProblem(props: { problem: Problem; onSolved: () => void }) {
  const { problem, onSolved } = props;
  const list = useRequest(
    (signal) => unwrap(engine.GET('/api/v1/core/workspaces', { signal })),
    [problem],
  );
  return (
    <main className="app-start">
      <div className="nx-stack">
        <h1 tabIndex={-1}>Your workspace is not open</h1>
        <ErrorState problem={problem} />
        <Load state={list} loadingLabel="Looking for your workspaces">
          {(all) => {
            const known = all.filter((one): one is Known => Boolean(one.id));
            // The engine puts the one that was used last first. That is the one with the problem.
            const [last, ...others] = known;
            return (
              <>
                {last && <LastOne workspace={last} problem={problem} onSolved={onSolved} />}
                <Others workspaces={others} onSolved={onSolved} />
              </>
            );
          }}
        </Load>
      </div>
    </main>
  );
}

function openWorkspace(id: string): Promise<Workspace> {
  return unwrap(
    engine.POST('/api/v1/core/workspaces/{workspace_id}/open', {
      params: { path: { workspace_id: id } },
    }),
  );
}

/** Does something with a workspace, and shows what went wrong. */
function useStep(onSolved: () => void) {
  const [busy, setBusy] = useState<string | null>(null);
  const [problem, setProblem] = useState<Problem | null>(null);
  async function run(name: string, step: () => Promise<unknown>) {
    setBusy(name);
    setProblem(null);
    try {
      await step();
      onSolved();
    } catch (error) {
      setProblem(toProblem(error));
    } finally {
      setBusy(null);
    }
  }
  return { busy, problem, run };
}

function LastOne(props: { workspace: Known; problem: Problem; onSolved: () => void }) {
  const { workspace, problem, onSolved } = props;
  const step = useStep(onSolved);
  const [restoring, setRestoring] = useState(false);
  return (
    <Card
      title={workspace.name ?? 'The last workspace'}
      actions={
        <>
          {problem.code === 'core.workspace_damaged' && (
            <Button onClick={() => setRestoring(true)}>Go back to the last good copy</Button>
          )}
          <Button
            icon="refresh"
            busy={step.busy === 'open'}
            onClick={() => void step.run('open', () => openWorkspace(workspace.id))}
          >
            Try again
          </Button>
        </>
      }
    >
      <p dir="auto">{workspace.folder}</p>
      {step.problem && step.problem.code !== problem.code && (
        <ErrorState problem={step.problem} compact />
      )}
      {problem.code === 'core.unsafe_folder' && (
        <MoveForm workspace={workspace} onSolved={onSolved} />
      )}
      {restoring && (
        <RestoreDialog
          workspace={workspace}
          onSolved={onSolved}
          onClose={() => setRestoring(false)}
        />
      )}
    </Card>
  );
}

function RestoreDialog(props: { workspace: Known; onSolved: () => void; onClose: () => void }) {
  const path = { workspace_id: props.workspace.id };
  const copies = useRequest(
    (signal) =>
      unwrap(
        engine.GET('/api/v1/core/workspaces/{workspace_id}/backups', { params: { path }, signal }),
      ),
    [props.workspace.id],
  );
  return (
    <ConfirmDialog
      open
      title="Go back to the last good copy?"
      confirmLabel="Go back"
      onConfirm={async () => {
        await unwrap(
          engine.POST('/api/v1/core/workspaces/{workspace_id}/restore', { params: { path } }),
        );
        props.onSolved();
      }}
      onClose={props.onClose}
    >
      <Load state={copies} loadingLabel="Looking for copies">
        {([newest]) =>
          newest ? (
            <p>
              The newest copy is from {formatDateTime(newest.made_at)}. What you did after that is
              not in it. The damaged file is kept beside it, and nothing is deleted.
            </p>
          ) : (
            <p>There is no copy of this workspace yet.</p>
          )
        }
      </Load>
    </ConfirmDialog>
  );
}

function MoveForm(props: { workspace: Known; onSolved: () => void }) {
  const form = useForm({
    initial: { folder: '' },
    validate: (values) => ({ folder: values.folder.trim() ? null : 'Enter the new folder.' }),
    onSubmit: async (values) => {
      await unwrap(
        engine.POST('/api/v1/core/workspaces/{workspace_id}/move', {
          params: { path: { workspace_id: props.workspace.id } },
          body: { folder: values.folder.trim() },
        }),
      );
      await openWorkspace(props.workspace.id);
      props.onSolved();
    },
  });
  return (
    <Form form={form} submitLabel="Move the workspace">
      <TextField
        label="New folder"
        hint="The full path of an empty or new folder on this computer, outside synced and shared folders."
        dir="ltr"
        autoComplete="off"
        {...form.field('folder')}
      />
    </Form>
  );
}

function Others(props: { workspaces: readonly Known[]; onSolved: () => void }) {
  const { workspaces, onSolved } = props;
  const step = useStep(onSolved);
  const form = useForm({
    initial: { name: '' },
    validate: (values) => ({ name: values.name.trim() ? null : 'Enter a name.' }),
    onSubmit: async (values) => {
      await unwrap(engine.POST('/api/v1/core/workspaces', { body: { name: values.name.trim() } }));
      onSolved();
    },
  });
  return (
    <Card title="Choose another workspace">
      <div className="nx-stack">
        {workspaces.map((one) => (
          <div key={one.id} className="nx-row">
            <Button
              busy={step.busy === one.id}
              onClick={() => void step.run(one.id, () => openWorkspace(one.id))}
            >
              Open “{one.name}”
            </Button>
            <span className="nx-hint" dir="auto">
              {one.folder}
            </span>
          </div>
        ))}
        {step.problem && <ErrorState problem={step.problem} compact />}
        <Form form={form} submitLabel="Create a new workspace">
          <TextField label="Name of a new workspace" autoComplete="off" {...form.field('name')} />
        </Form>
      </div>
    </Card>
  );
}
