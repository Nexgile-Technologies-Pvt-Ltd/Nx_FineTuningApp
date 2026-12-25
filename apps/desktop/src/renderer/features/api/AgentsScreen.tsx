/** What coding agents want to do, and the answer of a person (INT-7). */
import { type Schemas, unwrap } from '@nexgile/api-client';
import {
  Button,
  Card,
  DataTable,
  EmptyState,
  ErrorState,
  formatDateTime,
  Load,
  Notice,
  type Problem,
  StatusLabel,
  type Tone,
  TextField,
  toProblem,
  useRequest,
} from '@nexgile/ui';
import { useEffect, useRef, useState } from 'react';
import { engine } from '../../app/engine';
import { ApiFrame } from './ApiFrame';

type Errand = Schemas['Errand'];

const STATES: Record<Errand['state'], { tone: Tone; words: string }> = {
  waiting: { tone: 'warn', words: 'Waits for you' },
  allowed: { tone: 'good', words: 'Allowed, not done yet' },
  refused: { tone: 'bad', words: 'Refused' },
  done: { tone: 'good', words: 'Done' },
  too_late: { tone: 'quiet', words: 'Too late' },
};
const WHY: Record<Errand['kind'], string> = {
  money: 'This can cost money',
  deletes: 'This deletes something for good',
};
const LOOK_EVERY = 5000;

export function AgentsScreen() {
  const errands = useRequest((signal) => unwrap(engine.GET('/api/v1/api/errands', { signal })), []);
  // An agent asks at any time, and nobody should have to load the page again to see it.
  const reload = useRef(errands.reload);
  reload.current = errands.reload;
  useEffect(() => {
    const timer = setInterval(() => reload.current(), LOOK_EVERY);
    return () => clearInterval(timer);
  }, []);
  return (
    <ApiFrame active="/api/agents">
      <Notice tone="info" title="What an agent can do by itself">
        A coding agent with a key for agents can read, prepare data and train on this computer. It
        can never approve a dataset or a release. When something costs money or deletes something,
        it asks here first. The guide says how to connect one.
      </Notice>
      <Load state={errands} loadingLabel="Looking what agents ask">
        {(list) => {
          const waiting = list.filter((errand) => errand.state === 'waiting');
          return (
            <>
              <Card title="Waiting for you">
                <div className="nx-stack" aria-live="polite">
                  {waiting.length === 0 && (
                    <EmptyState title="No agent waits for you">
                      What an agent wants to do shows up here by itself.
                    </EmptyState>
                  )}
                  {waiting.map((errand) => (
                    <Question key={errand.id} errand={errand} onAnswered={errands.reload} />
                  ))}
                </div>
              </Card>
              <Earlier errands={list.filter((errand) => errand.state !== 'waiting')} />
            </>
          );
        }}
      </Load>
    </ApiFrame>
  );
}

function Question({ errand, onAnswered }: { errand: Errand; onAnswered: () => void }) {
  const [reason, setReason] = useState('');
  const [busy, setBusy] = useState(false);
  const [problem, setProblem] = useState<Problem | null>(null);

  async function answer(allow: boolean) {
    setBusy(true);
    setProblem(null);
    try {
      const params = { path: { errand_id: errand.id } };
      const body = { allow, reason };
      await unwrap(engine.POST('/api/v1/api/errands/{errand_id}/answer', { params, body }));
      onAnswered();
    } catch (error) {
      setProblem(toProblem(error));
      setBusy(false);
    }
  }

  return (
    <section className="nx-stack" aria-label={errand.title}>
      <h3>{errand.title}</h3>
      <p>
        <StatusLabel tone="warn">{WHY[errand.kind]}</StatusLabel> The agent “{errand.agent}” asked
        on {formatDateTime(errand.asked_at)}. You can answer until {formatDateTime(errand.ends_at)}.
      </p>
      <ul>
        {errand.facts.map((fact) => (
          <li key={fact}>{fact}</li>
        ))}
      </ul>
      <TextField
        label="Reason"
        hint="You can leave it empty. The agent reads it, and the activity log keeps it."
        maxLength={500}
        value={reason}
        onChange={setReason}
      />
      {problem && <ErrorState problem={problem} compact />}
      <div className="nx-form-buttons">
        <Button busy={busy} onClick={() => answer(false)}>
          Refuse
        </Button>
        <Button variant="primary" busy={busy} onClick={() => answer(true)}>
          Allow it once
        </Button>
      </div>
    </section>
  );
}

function Earlier({ errands }: { errands: readonly Errand[] }) {
  return (
    <Card title="Earlier">
      <DataTable
        label="What agents asked earlier"
        rows={errands}
        rowId={(errand) => errand.id}
        whenEmpty={<EmptyState title="No agent has asked for anything yet" />}
        columns={[
          { id: 'what', header: 'What', cell: (errand) => errand.title, grow: 3 },
          { id: 'agent', header: 'Agent', cell: (errand) => errand.agent, grow: 2 },
          {
            id: 'state',
            header: 'State',
            cell: (errand) => {
              const { tone, words } = STATES[errand.state];
              return <StatusLabel tone={tone}>{words}</StatusLabel>;
            },
            grow: 2,
          },
          {
            id: 'who',
            header: 'Answer',
            cell: (errand) =>
              errand.decided_at
                ? `${errand.decided_by}, ${formatDateTime(errand.decided_at)}${errand.reason ? `: ${errand.reason}` : ''}`
                : 'None',
            grow: 3,
          },
        ]}
      />
    </Card>
  );
}
