/** Copies of the training runs of a project in MLflow or Weights & Biases (INT-4). */
import { unwrap } from '@nexgile/api-client';
import {
  Button,
  Card,
  ConfirmDialog,
  DataTable,
  Dialog,
  EmptyState,
  ErrorState,
  formatDateTime,
  formatNumber,
  KeyValueList,
  Load,
  Notice,
  PageHeader,
  type Problem,
  StatusLabel,
  toProblem,
  useRequest,
} from '@nexgile/ui';
import { useState } from 'react';
import { Link } from 'react-router';
import { engine } from '../../app/engine';
import type { ScreenProps } from '../../app/feature';
import { useLiveReload } from '../../app/live';
import { useRights } from '../../app/rights';
import { type Copy, PARTS, stateOf, stateOfCopy, type Target, TOOLS } from './copies';
import { TargetForm } from './TargetForm';

export function CopiesScreen(props: ScreenProps) {
  const projectId = props.projectId ?? props.query.get('project');
  return (
    <div className="nx-stack">
      <PageHeader title="Copies of runs">
        Does your team already keep its runs in MLflow or Weights &amp; Biases? The app can send a
        copy of every training run of this project there. The registry of this app stays the
        official one.
      </PageHeader>
      {projectId ? (
        <Copies projectId={projectId} />
      ) : (
        <EmptyState title="No project is open">
          Runs belong to a project. Open a project first, then come back.
        </EmptyState>
      )}
    </div>
  );
}

function Copies({ projectId }: { projectId: string }) {
  const params = { path: { project_id: projectId } };
  const target = useRequest(
    (signal) =>
      unwrap(engine.GET('/api/v1/api/projects/{project_id}/run-target', { params, signal })),
    [projectId],
  );
  const copies = useRequest(
    (signal) =>
      unwrap(engine.GET('/api/v1/api/projects/{project_id}/run-copies', { params, signal })),
    [projectId],
  );
  const reload = () => {
    target.reload();
    copies.reload();
  };
  useLiveReload(['api.run_copies_changed'], reload);
  return (
    <>
      <Load state={target} loadingLabel="Looking where the copies go">
        {(now) => <TargetCard projectId={projectId} target={now} onChanged={reload} />}
      </Load>
      {target.status === 'ready' && target.data && (
        <Load state={copies} loadingLabel="Loading the copies">
          {(list) => (
            <CopiesCard copies={list} toolName={TOOLS[target.data?.tool ?? 'mlflow'].name} />
          )}
        </Load>
      )}
    </>
  );
}

function TargetCard(props: { projectId: string; target: Target | null; onChanged: () => void }) {
  const { projectId, target, onChanged } = props;
  const can = useRights();
  const mayChange = can('manage', projectId);
  const [changing, setChanging] = useState(false);
  const [removing, setRemoving] = useState(false);
  const [busy, setBusy] = useState<'try' | 'turn' | null>(null);
  const [problem, setProblem] = useState<Problem | null>(null);
  const params = { path: { project_id: projectId } };

  async function run(what: 'try' | 'turn', work: () => Promise<unknown>) {
    setBusy(what);
    setProblem(null);
    try {
      await work();
      onChanged();
    } catch (error) {
      setProblem(toProblem(error));
    } finally {
      setBusy(null);
    }
  }
  const tryNow = () =>
    run('try', () =>
      unwrap(engine.POST('/api/v1/api/projects/{project_id}/run-target/try', { params })),
    );
  const turn = () => {
    const body = { on: !target?.is_on };
    return run('turn', () =>
      unwrap(engine.POST('/api/v1/api/projects/{project_id}/run-target/switch', { params, body })),
    );
  };

  const dialog = (
    <Dialog
      open={changing}
      title={target ? 'Change where the copies go' : 'Send copies of runs'}
      onClose={() => setChanging(false)}
    >
      <TargetForm
        projectId={projectId}
        target={target}
        onCancel={() => setChanging(false)}
        onSaved={() => {
          setChanging(false);
          // Say at once whether the tool answers and takes the key.
          void tryNow();
        }}
      />
    </Dialog>
  );
  if (!target) {
    return (
      <Card title="Where the copies go">
        <EmptyState
          title="Nothing leaves the app"
          action={
            mayChange && (
              <Button variant="primary" onClick={() => setChanging(true)}>
                Choose a tool
              </Button>
            )
          }
        >
          {mayChange
            ? 'Choose MLflow or Weights & Biases, and what the copies hold. Texts of documents, prompts and answers are never sent.'
            : 'An admin of this project can choose MLflow or Weights & Biases here.'}
        </EmptyState>
        {dialog}
      </Card>
    );
  }
  const tool = TOOLS[target.tool];
  const state = stateOf(target);
  const parts = PARTS.filter((part) => target.sends[part.id]).map((part) => part.label);
  return (
    <Card
      title="Where the copies go"
      actions={
        <>
          {can('build', projectId) && (
            <Button busy={busy === 'try'} onClick={tryNow}>
              Try now
            </Button>
          )}
          {mayChange && (
            <>
              <Button busy={busy === 'turn'} onClick={turn}>
                {target.is_on ? 'Stop for now' : 'Go on'}
              </Button>
              <Button onClick={() => setRemoving(true)}>Remove</Button>
              <Button variant="primary" onClick={() => setChanging(true)}>
                Change
              </Button>
            </>
          )}
        </>
      }
    >
      <div className="nx-stack">
        {problem && <ErrorState problem={problem} compact />}
        {target.problem && (
          <Notice tone="bad" title={target.problem.detail}>
            <p>{target.problem.next_step}</p>
            <p>
              Training goes on. Since {formatDateTime(target.problem.since)}
              {target.problem.next_try_at &&
                `, and the next try is at ${formatDateTime(target.problem.next_try_at)}`}
              .
            </p>
          </Notice>
        )}
        <KeyValueList
          items={[
            { label: 'State', value: <StatusLabel tone={state.tone}>{state.words}</StatusLabel> },
            { label: 'Tool', value: tool.name },
            {
              label: 'Address',
              value: (
                <>
                  <code>{target.address}</code>
                  {target.outside_confirmed_at &&
                    ` (outside your network, confirmed ${formatDateTime(target.outside_confirmed_at)})`}
                </>
              ),
            },
            { label: tool.place, value: target.place },
            {
              label: 'In a copy',
              value: ['Name and state', ...parts].join(', '),
            },
            {
              label: 'Which runs',
              value: target.earlier_runs
                ? 'All runs of this project'
                : 'Runs that ended after you turned this on',
            },
            {
              label: 'Key',
              value: target.has_key ? 'In the secret store of this app' : 'None',
            },
          ]}
        />
      </div>
      {dialog}
      <ConfirmDialog
        open={removing}
        title={`Send no more copies to ${tool.name}?`}
        confirmLabel="Remove"
        danger
        onClose={() => setRemoving(false)}
        onConfirm={async () => {
          await unwrap(engine.DELETE('/api/v1/api/projects/{project_id}/run-target', { params }));
          setRemoving(false);
          onChanged();
        }}
      >
        The app forgets the address and the key. The copies that are there stay, and you can delete
        them there.
      </ConfirmDialog>
    </Card>
  );
}

function CopiesCard({ copies, toolName }: { copies: readonly Copy[]; toolName: string }) {
  const [shown, setShown] = useState<Copy | null>(null);
  return (
    <Card title={`Runs in ${toolName}`}>
      <DataTable
        label={`Runs in ${toolName}`}
        layout="fit"
        rows={copies}
        rowId={(copy) => copy.run_id}
        whenEmpty={
          <EmptyState title="No copy yet">
            The next training run of this project gets one. Its numbers arrive at every checkpoint.
          </EmptyState>
        }
        columns={[
          {
            id: 'run',
            header: 'Run',
            cell: (copy) => <Link to={`/training/runs/${copy.run_id}`}>{copy.run_name}</Link>,
            grow: 3,
          },
          { id: 'line', header: 'Model line', cell: (copy) => copy.line_name, grow: 2 },
          {
            id: 'state',
            header: 'Copy',
            cell: (copy) => {
              const { tone, words } = stateOfCopy(copy);
              return <StatusLabel tone={tone}>{words}</StatusLabel>;
            },
            grow: 2,
          },
          {
            id: 'points',
            header: 'Numbers sent',
            cell: (copy) => formatNumber(copy.points),
            align: 'end',
          },
          {
            id: 'notes',
            header: 'Different there',
            cell: (copy) =>
              copy.notes.length ? (
                <Button
                  size="small"
                  aria-label={`What is different in the copy of “${copy.run_name}”`}
                  onClick={() => setShown(copy)}
                >
                  {`Show ${copy.notes.length}`}
                </Button>
              ) : (
                'Nothing'
              ),
          },
          {
            id: 'open',
            header: 'Open',
            cell: (copy) =>
              !copy.is_gone && (
                <a
                  href={copy.url}
                  target="_blank"
                  rel="noreferrer"
                  aria-label={`Open the copy of “${copy.run_name}” in ${toolName}`}
                >
                  {toolName}
                </a>
              ),
          },
        ]}
      />
      <Dialog
        open={shown !== null}
        title={`What is different in ${toolName}`}
        onClose={() => setShown(null)}
      >
        <ul>
          {shown?.notes.map((note) => (
            <li key={note}>{note}</li>
          ))}
        </ul>
      </Dialog>
    </Card>
  );
}
