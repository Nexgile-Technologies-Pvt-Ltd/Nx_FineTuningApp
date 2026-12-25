/** Where this version was published, and how far it is. */
import {
  Button,
  Card,
  ErrorState,
  formatBytes,
  formatDateTime,
  Load,
  type Loadable,
  type Problem,
  Progress,
  StatusLabel,
  toProblem,
} from '@nexgile/ui';
import { useState } from 'react';
import { giveUp, goOn, type Way } from './requests';
import { stateWords } from './words';

export function Ways(props: { state: Loadable<Way[]>; onChange: () => void }) {
  const { state, onChange } = props;
  // Before the first time there is nothing to say.
  if (state.status === 'ready' && state.data.length === 0) return null;
  return (
    <Card title="Uploads of this version">
      <Load state={state} loadingLabel="Looking for earlier uploads">
        {(all) => (
          <ul className="publishing-ways">
            {all.map((one) => (
              <li key={one.id}>
                <One way={one} onChange={onChange} />
              </li>
            ))}
          </ul>
        )}
      </Load>
    </Card>
  );
}

function One({ way, onChange }: { way: Way; onChange: () => void }) {
  const [busy, setBusy] = useState(false);
  const [problem, setProblem] = useState<Problem>();
  const { words, tone } = stateWords(way);

  async function act(action: () => Promise<unknown>) {
    setProblem(undefined);
    setBusy(true);
    try {
      await action();
      onChange();
    } catch (error) {
      setProblem(toProblem(error));
    } finally {
      setBusy(false);
    }
  }

  const { job } = way;
  return (
    <div className="nx-stack">
      <div className="nx-row">
        <StatusLabel tone={tone}>{words}</StatusLabel>
        <strong dir="auto">
          {way.server_name}, project {way.project_name_there}
        </strong>
        <span>{formatDateTime(way.created_at)}</span>
        {!way.with_rows && <span>Without the training rows</span>}
      </div>
      {way.state === 'sending' && <HowFar way={way} />}
      {way.state === 'stopped' && (
        <p>
          {way.problem} {way.next_step} {received(way)}
        </p>
      )}
      {way.state === 'arrived' && (
        <p>
          It is a candidate there. If the server does not know the signing key of this computer,
          somebody has to accept the version there before it can be loaded.
        </p>
      )}
      {problem && <ErrorState problem={problem} compact />}
      {way.state === 'stopped' && (
        <div className="nx-row">
          <Button variant="primary" busy={busy} onClick={() => void act(() => goOn(way.id))}>
            Let it go on
          </Button>
        </div>
      )}
      {way.state === 'sending' && job && (
        <div className="nx-row">
          <Button
            busy={busy || job.stopping === 'cancel'}
            onClick={() => void act(() => giveUp(job.id))}
          >
            Give up
          </Button>
        </div>
      )}
    </div>
  );
}

function HowFar({ way }: { way: Way }) {
  const total = Number(way.size_bytes ?? 0);
  const done = Number(way.received_bytes);
  return (
    <Progress
      label={way.job?.note ?? 'Waiting for its turn'}
      value={total > 0 ? done / total : null}
      {...(total > 0 ? { detail: `${formatBytes(done)} of ${formatBytes(total)}` } : {})}
    />
  );
}

const received = (way: Way): string =>
  Number(way.received_bytes) > 0
    ? `The server has ${formatBytes(Number(way.received_bytes))} of ${formatBytes(Number(way.size_bytes))} already, and they are not sent again.`
    : '';
