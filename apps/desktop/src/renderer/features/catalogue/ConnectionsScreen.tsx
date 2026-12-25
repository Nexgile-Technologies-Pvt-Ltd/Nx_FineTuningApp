/** Services that answer questions for the app: which models they offer, and with which key. */
import { unwrap } from '@nexgile/api-client';
import {
  Button,
  Card,
  ConfirmDialog,
  DataTable,
  Dialog,
  EmptyState,
  ErrorState,
  Load,
  Notice,
  PageHeader,
  plural,
  type Problem,
  StatusLabel,
  toProblem,
  useRequest,
} from '@nexgile/ui';
import { useState } from 'react';
import { Link } from 'react-router';
import { engine } from '../../app/engine';
import { ConnectionForm } from './ConnectionForm';
import type { Connection, ConnectionCheck } from './words';

export function ConnectionsScreen() {
  const [version, setVersion] = useState(0);
  const [editing, setEditing] = useState<Connection | 'new' | null>(null);
  const [removing, setRemoving] = useState<Connection | null>(null);
  const [checked, setChecked] = useState<{ name: string; result: ConnectionCheck } | null>(null);
  const [checking, setChecking] = useState<string | null>(null);
  const [problem, setProblem] = useState<Problem | null>(null);
  const state = useRequest(
    async (signal) => {
      const [connections, models] = await Promise.all([
        unwrap(engine.GET('/api/v1/llm/connections', { signal })),
        unwrap(engine.GET('/api/v1/catalogue/models', { signal })),
      ]);
      return { ...connections, models: models.items };
    },
    [version],
  );
  const reload = () => setVersion((old) => old + 1);
  const add = (
    <Button variant="primary" icon="add" onClick={() => setEditing('new')}>
      Add connection
    </Button>
  );

  async function check(connection: Connection) {
    setChecking(connection.id);
    setChecked(null);
    setProblem(null);
    try {
      const path = { params: { path: { connection_id: connection.id } } };
      const result = await unwrap(
        engine.POST('/api/v1/llm/connections/{connection_id}/check', path),
      );
      setChecked({ name: connection.name, result });
    } catch (error) {
      setProblem(toProblem(error));
    } finally {
      setChecking(null);
    }
  }

  return (
    <div className="nx-stack">
      <PageHeader
        title="Connections to model services"
        trail={<Link to="/catalogue">Model catalogue</Link>}
        actions={add}
      >
        A model that runs at its provider, or on a server of yours, needs a connection. Open models
        run on this computer without one. The terms of each model still decide what it may do.
      </PageHeader>
      <div role="status">{checked && <CheckResult {...checked} />}</div>
      {problem && <ErrorState problem={problem} compact />}
      <Load
        state={state}
        loadingLabel="Loading connections"
        isEmpty={(loaded) => loaded.connections.length === 0}
        whenEmpty={
          <EmptyState title="No connections yet" action={add}>
            Add one to use Claude, GPT, Gemini or Grok, or a model on a server of yours.
          </EmptyState>
        }
      >
        {(loaded) => (
          <Card title="Connections">
            <DataTable
              label="Connections"
              layout="fit"
              rows={loaded.connections}
              rowId={(row) => row.id}
              columns={[
                {
                  id: 'name',
                  header: 'Name',
                  grow: 2,
                  minWidth: 12,
                  cell: (row) => (
                    <div>
                      {row.name}
                      <div className="nx-hint">
                        {loaded.kinds.find((kind) => kind.kind === row.kind)?.title}, {row.base_url}
                      </div>
                    </div>
                  ),
                },
                {
                  id: 'models',
                  header: 'Models',
                  cell: (row) => plural(row.models.length, 'model', 'models'),
                },
                { id: 'state', header: 'State', minWidth: 12, cell: connectionState },
                {
                  id: 'actions',
                  header: 'Actions',
                  grow: 2,
                  minWidth: 18,
                  cell: (row) => (
                    <div className="nx-row">
                      <Button
                        size="small"
                        busy={checking === row.id}
                        aria-label={`Check “${row.name}”`}
                        onClick={() => check(row)}
                      >
                        Check
                      </Button>
                      <Button
                        size="small"
                        aria-label={`Change “${row.name}”`}
                        onClick={() => setEditing(row)}
                      >
                        Change
                      </Button>
                      <Button
                        size="small"
                        aria-label={`Remove “${row.name}”`}
                        onClick={() => setRemoving(row)}
                      >
                        Remove
                      </Button>
                    </div>
                  ),
                },
              ]}
            />
          </Card>
        )}
      </Load>
      <KeptAnswers />
      <Dialog
        open={editing !== null}
        title={editing === 'new' ? 'Add a connection' : 'Change the connection'}
        onClose={() => setEditing(null)}
      >
        {editing && state.status === 'ready' && (
          <ConnectionForm
            connection={editing === 'new' ? null : editing}
            kinds={state.data.kinds}
            models={state.data.models}
            onCancel={() => setEditing(null)}
            onSaved={() => {
              setEditing(null);
              reload();
            }}
          />
        )}
      </Dialog>
      <ConfirmDialog
        open={removing !== null}
        title={`Remove “${removing?.name}”?`}
        confirmLabel="Remove connection"
        onClose={() => setRemoving(null)}
        onConfirm={async () => {
          if (!removing) return;
          const path = { params: { path: { connection_id: removing.id } } };
          await unwrap(engine.DELETE('/api/v1/llm/connections/{connection_id}', path));
          reload();
        }}
      >
        <p>
          The app deletes its key and stops calling this address. Work that needs one of its models
          stops until another connection offers it. What was recorded about past calls stays.
        </p>
      </ConfirmDialog>
    </div>
  );
}

function connectionState(row: Connection) {
  if (!row.address_allowed) {
    return <StatusLabel tone="warn">Address not allowed yet</StatusLabel>;
  }
  if (row.has_key) return <StatusLabel tone="good">Ready</StatusLabel>;
  return row.kind === 'compatible' ? (
    <StatusLabel tone="good">Ready, without a key</StatusLabel>
  ) : (
    <StatusLabel tone="bad">Key is missing</StatusLabel>
  );
}

function CheckResult({ name, result }: { name: string; result: ConnectionCheck }) {
  const tone = !result.works ? 'bad' : result.missing.length > 0 ? 'warn' : 'good';
  return (
    <Notice tone={tone} title={`“${name}” ${result.works ? 'answers' : 'does not work yet'}`}>
      <p>
        {result.detail} {result.next_step}
      </p>
      {result.missing.length > 0 && (
        <ul>
          {result.missing.map((model) => (
            <li key={model.model_id}>
              {model.model_id}, entered as {model.service_name}
            </li>
          ))}
        </ul>
      )}
    </Notice>
  );
}

function KeptAnswers() {
  const [asking, setAsking] = useState(false);
  const [version, setVersion] = useState(0);
  const state = useRequest(
    (signal) => unwrap(engine.GET('/api/v1/llm/answers', { signal })),
    [version],
  );
  return (
    <Card title="Kept answers">
      <Load state={state} loadingLabel="Counting">
        {(kept) => (
          <div className="nx-stack">
            <p>
              The app keeps each complete answer for {kept.keep_days} days, so that the same
              question is not paid for twice. Now it keeps {plural(kept.count, 'answer', 'answers')}
              .
            </p>
            <div>
              <Button
                blockedReason={kept.count === 0 ? 'No answer is kept now.' : undefined}
                onClick={() => setAsking(true)}
              >
                Forget kept answers
              </Button>
            </div>
          </div>
        )}
      </Load>
      <ConfirmDialog
        open={asking}
        title="Forget all kept answers?"
        confirmLabel="Forget kept answers"
        onClose={() => setAsking(false)}
        onConfirm={async () => {
          await unwrap(engine.DELETE('/api/v1/llm/answers'));
          setVersion((old) => old + 1);
        }}
      >
        <p>
          The next time that the app asks the same question, the model answers again, and the call
          costs money again. Datasets and reports keep the answers that they already use.
        </p>
      </ConfirmDialog>
    </Card>
  );
}
