/**
 * Opens by itself when something happened to the jobs that the user has not seen: the app or
 * the computer stopped under them, or they ended while no window was open.
 */
import { type Schemas, unwrap } from '@nexgile/api-client';
import {
  Button,
  Dialog,
  ErrorState,
  formatDateTime,
  JobStatusLabel,
  useRequest,
} from '@nexgile/ui';
import { useState } from 'react';
import { engine } from '../../../app/engine';
import { useAction } from '../workspaces/useAction';
import { background } from './background';

type Job = Schemas['JobInfo'];
type Ended = Pick<
  Job,
  'id' | 'title' | 'state' | 'reason' | 'next_step' | 'screen_path' | 'finished_at'
>;

/** The engine gives this code to a paused job that a crash or a power cut stopped. */
const INTERRUPTED = 'core.job_interrupted';

async function whatHappened(signal: AbortSignal): Promise<{ stopped: Job[]; ended: Ended[] }> {
  const list = (state: 'paused' | 'ended') =>
    unwrap(engine.GET('/api/v1/core/jobs', { params: { query: { state, limit: 100 } }, signal }));
  const since = (await background()?.away()) ?? null;
  const [paused, ended, runs] = await Promise.all([
    list('paused'),
    since ? list('ended') : null,
    since ? background()?.endedRuns() : null,
  ]);
  const from = since ? Date.parse(since) : 0;
  return {
    stopped: paused.items.filter((job) => job.code === INTERRUPTED),
    ended: [...(ended?.items ?? []), ...(runs ?? [])].filter(
      ({ state, finished_at }) =>
        state !== 'cancelled' && finished_at !== null && Date.parse(finished_at) >= from,
    ),
  };
}

export function WhileAway() {
  const news = useRequest(whatHappened, []);
  const [closed, setClosed] = useState(false);
  /** Jobs that go on already. */
  const [going, setGoing] = useState<ReadonlySet<string>>(new Set());
  const action = useAction();
  if (closed || news.status !== 'ready') return null;
  const { stopped, ended } = news.data;
  if (stopped.length === 0 && ended.length === 0) return null;

  const waiting = stopped.filter((job) => !going.has(job.id));
  const close = () => {
    setClosed(true);
    void background()?.seen();
  };
  const letGoOn = async (jobs: readonly Job[]) => {
    for (const { id } of jobs) {
      const path = { job_id: id };
      await unwrap(engine.POST('/api/v1/core/jobs/{job_id}/resume', { params: { path } }));
      setGoing((old) => new Set([...old, id]));
    }
  };
  return (
    <Dialog
      open
      title={stopped.length > 0 ? 'Some work was interrupted' : 'While the window was closed'}
      onClose={close}
      footer={
        waiting.length === 0 ? (
          <Button variant="primary" onClick={close}>
            Continue
          </Button>
        ) : (
          <>
            <Button onClick={close}>Leave paused</Button>
            <Button
              variant="primary"
              busy={action.busy === 'all'}
              onClick={() =>
                void action.run('all', async () => {
                  await letGoOn(waiting);
                  close();
                })
              }
            >
              {waiting.length === 1 ? 'Go on from the last saved point' : 'Let all go on'}
            </Button>
          </>
        )
      }
    >
      <div className="nx-stack">
        {stopped.length > 0 && (
          <ul className="desktop-list" aria-label="Interrupted jobs">
            {stopped.map((job) => (
              <li key={job.id} className="desktop-job">
                <strong dir="auto">{job.title}</strong>
                <span dir="auto">{job.reason}</span>
                {stopped.length > 1 &&
                  (going.has(job.id) ? (
                    <span role="status">It goes on.</span>
                  ) : (
                    <span>
                      <Button
                        size="small"
                        busy={action.busy === job.id}
                        onClick={() => void action.run(job.id, () => letGoOn([job]))}
                      >
                        Go on
                      </Button>
                    </span>
                  ))}
              </li>
            ))}
          </ul>
        )}
        {action.problem && <ErrorState problem={action.problem} compact />}
        {waiting.length > 0 && (
          <p className="nx-hint">
            Paused jobs stay in the list “Jobs” at the top, where you can let them go on later.
          </p>
        )}
        {ended.length > 0 && (
          <section>
            {stopped.length > 0 && <h3>Ended while the window was closed</h3>}
            <ul className="desktop-list" aria-label="Ended jobs">
              {ended.map((job) => (
                <li key={job.id} className="desktop-job">
                  <span className="nx-row">
                    {job.screen_path ? (
                      <a href={`#${job.screen_path}`} onClick={close} dir="auto">
                        {job.title}
                      </a>
                    ) : (
                      <strong dir="auto">{job.title}</strong>
                    )}
                    <JobStatusLabel state={job.state} />
                  </span>
                  {job.reason && (
                    <span dir="auto">
                      {job.reason} {job.next_step}
                    </span>
                  )}
                  <span className="nx-hint">{formatDateTime(job.finished_at ?? '')}</span>
                </li>
              ))}
            </ul>
          </section>
        )}
      </div>
    </Dialog>
  );
}
