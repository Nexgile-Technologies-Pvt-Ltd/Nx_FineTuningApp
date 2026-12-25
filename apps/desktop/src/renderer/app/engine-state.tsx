/** Says what the engine does while it starts, starts again, or cannot start. */
import { Button, ErrorState, LoadingState, Notice } from '@nexgile/ui';
import { useEffect, useState } from 'react';
import type { EngineState } from '../../preload/contract';

/** In a browser there is no supervisor to ask. A missing engine then shows in each request. */
const RUNNING: EngineState = { status: 'ready', attempt: 0 };

export function useEngineState(): EngineState {
  const [state, setState] = useState<EngineState>(() =>
    window.nx?.engine ? { status: 'starting', attempt: 0 } : RUNNING,
  );
  useEffect(() => {
    const engine = window.nx?.engine;
    if (!engine) return undefined;
    let told = false;
    const stop = engine.onState((next) => {
      told = true;
      setState(next);
    });
    void engine.state().then((now) => {
      // A message that came in the meantime is newer.
      if (!told) setState(now);
    });
    return stop;
  }, []);
  return state;
}

function progressWords(state: EngineState): string {
  const { progress } = state;
  if (!progress) return 'Starting the engine';
  return progress.total === undefined
    ? progress.step
    : `${progress.step}: ${progress.done ?? 0} of ${progress.total}`;
}

/** The whole window, until the engine has answered for the first time. */
export function EngineStart({ state }: { state: EngineState }) {
  const [since] = useState(() => Date.now());
  if (state.status !== 'failed') {
    return (
      <main className="app-start">
        <LoadingState label={progressWords(state)} since={since} />
      </main>
    );
  }
  return (
    <main className="app-start">
      <EngineFailed state={state} />
    </main>
  );
}

function EngineFailed({ state }: { state: EngineState }) {
  const problem = state.problem ?? {
    status: 503,
    code: 'app.engine_failed',
    detail: 'The engine does not start.',
    next_step: 'Try again. If it happens again, restart the computer.',
  };
  return (
    <>
      <ErrorState problem={problem} onRetry={() => void window.nx?.engine?.retry()} />
      {problem.steps && problem.steps.length > 0 && (
        <ol className="app-start-steps">
          {problem.steps.map((step) => (
            <li key={step}>{step}</li>
          ))}
        </ol>
      )}
    </>
  );
}

/** Above the open screen, which stays as it is, when the engine stops later on. */
export function EngineBanner({ state }: { state: EngineState }) {
  if (state.status === 'ready') return null;
  if (state.status === 'failed') {
    return (
      <Notice
        tone="bad"
        title={state.problem?.detail ?? 'The engine has stopped.'}
        action={
          <Button icon="refresh" onClick={() => void window.nx?.engine?.retry()}>
            Start it again
          </Button>
        }
      >
        {state.problem?.next_step ?? 'Nothing can be loaded or saved until it runs.'}
      </Notice>
    );
  }
  return (
    <Notice tone="warn" title="The engine is starting again">
      Nothing can be loaded or saved until it runs. This screen stays as it is.
    </Notice>
  );
}
