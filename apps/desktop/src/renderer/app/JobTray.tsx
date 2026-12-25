/** Slow work, wherever it was started. It stays in reach on every screen. */
import {
  announce,
  Button,
  ConfirmDialog,
  ErrorState,
  JobStatusLabel,
  formatDateTime,
  formatDuration,
  formatNumber,
  Load,
  type Problem,
  Progress,
  SidePanel,
  toProblem,
  useRequest,
} from '@nexgile/ui';
import { type ReactNode, useEffect, useRef, useState } from 'react';
import { Link, useSearchParams } from 'react-router';
import type { Job } from './jobs';

export type JobAction = 'pause' | 'resume' | 'cancel' | 'start-again';

export interface JobSource {
  load: (signal: AbortSignal) => Promise<readonly Job[]>;
  /** One job, also when it ended long ago. */
  find: (id: string, signal: AbortSignal) => Promise<Job>;
  /** Calls back when a job changes or gets further. */
  listen: (changed: () => void) => () => void;
  act: (id: string, action: JobAction) => Promise<void>;
}

/** In the address, so that a link can open one job on top of any screen. */
const WANTED = 'job';

/** Shows one job, and leaves the open screen as it is. */
export function JobLink(props: { id: string; children: ReactNode }) {
  const [query] = useSearchParams();
  const next = new URLSearchParams(query);
  next.set(WANTED, props.id);
  return <Link to={{ search: `?${next}` }}>{props.children}</Link>;
}

const isActive = (job: Job) => ['queued', 'running', 'paused'].includes(job.state);

const STOPPED: Partial<Record<Job['state'], string>> = {
  paused: 'paused',
  succeeded: 'done',
  failed: 'failed',
  cancelled: 'cancelled',
};
/** More than these at once are one sentence. */
const SENTENCES = 3;

/**
 * Tells people who use a screen reader, on every screen, that a job has stopped. How far a job is
 * changes every second, and nobody wants to hear that.
 */
function useSpokenEnds(jobs: readonly Job[] | null): void {
  const running = useRef(new Set<string>());
  useEffect(() => {
    if (!jobs) return;
    const stopped = jobs.filter((job) => STOPPED[job.state] && running.current.has(job.id));
    running.current = new Set(jobs.filter((job) => !STOPPED[job.state]).map((job) => job.id));
    if (stopped.length > SENTENCES) {
      const failed = stopped.filter((job) => job.state === 'failed').length;
      announce(`${stopped.length} jobs have stopped. ${failed} of them failed.`);
    } else if (stopped.length > 0) {
      announce(
        stopped
          .map((job) =>
            [`“${job.title}”: ${STOPPED[job.state]}.`, job.reason, job.next_step]
              .filter(Boolean)
              .join(' '),
          )
          .join(' '),
      );
    }
  }, [jobs]);
}

export function JobTray({ source }: { source: JobSource }) {
  const jobs = useRequest(source.load, [source]);
  const [open, setOpen] = useState(false);
  const [query, setQuery] = useSearchParams();
  const wanted = query.get(WANTED);
  const one = useRequest(
    async (signal) => (wanted ? await source.find(wanted, signal) : null),
    [source, wanted],
  );
  const { status, reload } = jobs;
  useSpokenEnds(status === 'ready' ? jobs.data : null);
  const reloadOne = one.reload;
  useEffect(
    () =>
      source.listen(() => {
        reload();
        if (wanted) reloadOne();
      }),
    [source, reload, reloadOne, wanted],
  );

  function close() {
    setOpen(false);
    if (!wanted) return;
    setQuery(
      (old) => {
        const next = new URLSearchParams(old);
        next.delete(WANTED);
        return next;
      },
      { replace: true },
    );
  }
  const row = (job: Job) => (
    <Row
      key={job.id}
      job={job}
      act={async (action) => {
        await source.act(job.id, action);
        reload();
        if (wanted) reloadOne();
      }}
      onLeave={() => setOpen(false)}
    />
  );

  const active = status === 'ready' ? jobs.data.filter(isActive) : [];
  return (
    <>
      <Button icon="jobs" onClick={() => setOpen(true)}>
        {active.length === 0 ? 'Jobs' : `Jobs: ${formatNumber(active.length)} active`}
      </Button>
      <SidePanel open={open || wanted !== null} title="Jobs" onClose={close}>
        {wanted && (
          <Load state={one} loadingLabel="Loading the job">
            {(job) => <ul className="app-jobs app-jobs-wanted">{job && row(job)}</ul>}
          </Load>
        )}
        <Load
          state={jobs}
          loadingLabel="Loading jobs"
          isEmpty={(all) => all.length === 0}
          whenEmpty={<p>No job has run yet. Training, imports and tests show up here.</p>}
        >
          {(all) => (
            <ul className="app-jobs">
              {all
                .filter((job) => job.id !== wanted)
                .sort(
                  (a, b) =>
                    Number(isActive(b)) - Number(isActive(a)) ||
                    b.changed_at.localeCompare(a.changed_at),
                )
                .map(row)}
            </ul>
          )}
        </Load>
      </SidePanel>
    </>
  );
}

/** What the job is, how far it is, and what can be done with it. */
function Row(props: { job: Job; act: (action: JobAction) => Promise<void>; onLeave: () => void }) {
  const { job } = props;
  const [busy, setBusy] = useState<JobAction | null>(null);
  const [asking, setAsking] = useState(false);
  const [problem, setProblem] = useState<Problem | null>(null);
  const [done, total] = [Number(job.done ?? 0), Number(job.total ?? 0)];

  async function act(action: JobAction) {
    setBusy(action);
    setProblem(null);
    try {
      await props.act(action);
    } catch (error) {
      setProblem(toProblem(error));
    } finally {
      setBusy(null);
    }
  }
  const button = (action: JobAction, label: string) => (
    <Button size="small" busy={busy === action} onClick={() => void act(action)}>
      {label}
    </Button>
  );

  return (
    <li>
      <div className="app-job-head">
        {job.screen_path ? (
          <Link to={job.screen_path} onClick={props.onLeave} dir="auto">
            {job.title}
          </Link>
        ) : (
          <span dir="auto">{job.title}</span>
        )}
        <JobStatusLabel state={job.state} />
      </div>
      {job.state === 'running' && (
        <Progress
          label={
            job.seconds_left === null
              ? 'Progress'
              : `About ${formatDuration(job.seconds_left)} left`
          }
          value={total > 0 ? done / total : null}
          {...(total > 0 ? { detail: `${formatNumber(done)} of ${formatNumber(total)}` } : {})}
        />
      )}
      {isActive(job) && job.note && <p dir="auto">{job.note}</p>}
      {job.reason && (
        <p dir="auto">
          {job.reason} {job.next_step}
        </p>
      )}
      {!job.is_saved && <p>This state is not saved yet. Check that the disk is not full.</p>}
      <p className="nx-hint">{formatDateTime(job.changed_at)}</p>
      {problem && <ErrorState problem={problem} compact />}
      {job.stopping ? (
        <p className="nx-hint">{job.stopping === 'pause' ? 'It pauses soon.' : 'It stops soon.'}</p>
      ) : (
        (isActive(job) || job.can_start_again) && (
          <div className="nx-row">
            {job.state !== 'paused' && isActive(job) && job.can_pause && button('pause', 'Pause')}
            {job.state === 'paused' && button('resume', 'Go on')}
            {job.can_start_again && button('start-again', 'Start again')}
            {isActive(job) && (
              <Button size="small" onClick={() => setAsking(true)}>
                Stop
              </Button>
            )}
          </div>
        )
      )}
      <ConfirmDialog
        open={asking}
        title={`Stop “${job.title}”?`}
        confirmLabel="Stop the job"
        cancelLabel="Let it run"
        danger
        onConfirm={() => props.act('cancel')}
        onClose={() => setAsking(false)}
      >
        <p>What it has done so far may be lost. You can start it again from the beginning.</p>
      </ConfirmDialog>
    </li>
  );
}
