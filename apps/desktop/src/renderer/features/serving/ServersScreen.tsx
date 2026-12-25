/** The models that answer on this computer: state, memory, and how to stop them. */
import { unwrap } from '@nexgile/api-client';
import {
  announce,
  Button,
  Card,
  ConfirmDialog,
  EmptyState,
  ErrorState,
  formatBytes,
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
import { useEffect, useState } from 'react';
import { Link } from 'react-router';
import { engine } from '../../app/engine';
import { ENGINES, isMoving, NOT_RELEASED, PURPOSES, type Server, STATES } from './words';

/** A server can also stop by itself, so the screen always looks again, only less often. */
const LOOK_MS = { moving: 1000, quiet: 10_000 };

export function ServersScreen() {
  const servers = useRequest(
    (signal) => unwrap(engine.GET('/api/v1/serving/servers', { signal })),
    [],
  );
  const moving = servers.status === 'ready' && servers.data.items.some(isMoving);
  const { reload } = servers;

  useEffect(() => {
    const timer = setInterval(reload, moving ? LOOK_MS.moving : LOOK_MS.quiet);
    return () => clearInterval(timer);
  }, [moving, reload]);

  return (
    <>
      <PageHeader title="Model servers">
        The models that answer on this computer now. Each one uses memory until it is stopped.
      </PageHeader>
      <Load
        state={servers}
        loadingLabel="Looking for model servers"
        isEmpty={({ items }) => items.length === 0}
        whenEmpty={
          <EmptyState title="No model is running">
            A model starts when you chat with it, evaluate it or release it.
          </EmptyState>
        }
      >
        {({ items }) =>
          items.map((server) => <ServerCard key={server.id} server={server} onChanged={reload} />)
        }
      </Load>
    </>
  );
}

function ServerCard({ server, onChanged }: { server: Server; onChanged: () => void }) {
  const [asking, setAsking] = useState(false);
  const [problem, setProblem] = useState<Problem | null>(null);
  const { tone, word } = STATES[server.state];
  const failed = server.state === 'failed';

  async function stop() {
    setProblem(null);
    try {
      await unwrap(
        engine.POST('/api/v1/serving/servers/{endpoint_id}/stop', {
          params: { path: { endpoint_id: server.id } },
        }),
      );
      announce(failed ? `${server.name} is off the list.` : `${server.name} was stopped.`);
    } catch (error) {
      setProblem(toProblem(error));
    }
    setAsking(false);
    onChanged();
  }

  return (
    <Card
      title={server.name}
      actions={
        <>
          {server.is_test && <StatusLabel tone="warn">{NOT_RELEASED}</StatusLabel>}
          <StatusLabel tone={tone}>{word}</StatusLabel>
        </>
      }
    >
      {server.step && <p role="status">{server.step}…</p>}
      {server.reason && (
        <Notice tone={failed ? 'bad' : 'info'} title={server.reason}>
          {server.next_step}
        </Notice>
      )}
      <KeyValueList
        items={[
          { label: 'Used for', value: PURPOSES[server.purpose] },
          {
            label: 'Memory',
            value: server.memory_bytes
              ? `About ${formatBytes(server.memory_bytes)}, shared by all versions of one base model`
              : 'None',
          },
          ...(server.servers > 1
            ? [{ label: 'Copies', value: `${server.servers} servers, each on a GPU of its own` }]
            : []),
          { label: 'Weights', value: server.precision ?? 'unknown' },
          {
            label: 'Longest conversation',
            value: server.context_tokens
              ? `${formatNumber(server.context_tokens)} tokens`
              : 'unknown',
          },
          { label: 'Runs with', value: ENGINES[server.engine] },
          {
            label: 'Started',
            value: `${formatDateTime(server.created_at)}${
              server.restarts ? `, and again ${server.restarts} times after it had stopped` : ''
            }`,
          },
        ]}
      />
      {problem && <ErrorState problem={problem} compact />}
      {server.version_id && (
        <p>
          <Link to={`/registry/versions/${server.version_id}`}>Look at this version</Link>
        </p>
      )}
      {server.state === 'sleeping' && (
        <p>Its memory is free. The next question starts it again, and that one has to wait.</p>
      )}
      {server.is_live && server.line_id ? (
        <p>
          It answers real users.{' '}
          <Link to={`/serving/live/${server.line_id}`}>Switch it, or take it down</Link>
        </p>
      ) : failed ? (
        <Button onClick={stop}>Take off the list</Button>
      ) : (
        server.state !== 'draining' && (
          <Button onClick={() => setAsking(true)}>Stop this model</Button>
        )
      )}
      <ConfirmDialog
        open={asking}
        title={`Stop “${server.name}”?`}
        confirmLabel="Stop the model"
        cancelLabel="Keep it running"
        onConfirm={stop}
        onClose={() => setAsking(false)}
      >
        Answers that are being written end. The memory is free again when no other version of the
        same base model runs. You can start it again at any time.
      </ConfirmDialog>
    </Card>
  );
}
