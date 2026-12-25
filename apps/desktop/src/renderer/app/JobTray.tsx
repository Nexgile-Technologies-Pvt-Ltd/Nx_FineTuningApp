/** Slow work, wherever it was started. It stays in reach on every screen. */
import {
  Button,
  type JobState,
  JobStatusLabel,
  formatDateTime,
  formatDuration,
  formatNumber,
  Load,
  Progress,
  SidePanel,
  useRequest,
} from '@nexgile/ui';
import { useEffect, useState } from 'react';
import { Link } from 'react-router';

export interface JobSummary {
  id: string;
  /** In plain words: "Train Claims triage". */
  title: string;
  state: JobState;
  done: number | null;
  total: number | null;
  /** Null when there is not enough history to say. */
  secondsLeft: number | null;
  /** Why it failed, and what to do. */
  reason: string | null;
  nextStep: string | null;
  screenPath: string | null;
  changedAt: string;
}

export interface JobSource {
  load: (signal: AbortSignal) => Promise<readonly JobSummary[]>;
  /** Calls back when a job changes. */
  listen: (changed: () => void) => () => void;
}

const ACTIVE: readonly JobState[] = ['queued', 'running', 'paused'];

export function JobTray({ source }: { source: JobSource }) {
  const jobs = useRequest(source.load, [source]);
  const [open, setOpen] = useState(false);
  const { status } = jobs;
  const reload = 'reload' in jobs ? jobs.reload : undefined;
  useEffect(() => (reload ? source.listen(reload) : undefined), [source, reload]);

  const active = status === 'ready' ? jobs.data.filter((job) => ACTIVE.includes(job.state)) : [];
  return (
    <>
      <Button icon="jobs" onClick={() => setOpen(true)}>
        {active.length === 0 ? 'Jobs' : `Jobs: ${formatNumber(active.length)} running`}
      </Button>
      <SidePanel open={open} title="Jobs" onClose={() => setOpen(false)}>
        <Load
          state={jobs}
          loadingLabel="Loading jobs"
          isEmpty={(all) => all.length === 0}
          whenEmpty={<p>No job has run yet. Training, imports and tests show up here.</p>}
        >
          {(all) => (
            <ul className="app-jobs">
              {[...all]
                .sort(
                  (a, b) =>
                    Number(ACTIVE.includes(b.state)) - Number(ACTIVE.includes(a.state)) ||
                    b.changedAt.localeCompare(a.changedAt),
                )
                .map((job) => (
                  <Job key={job.id} job={job} onLeave={() => setOpen(false)} />
                ))}
            </ul>
          )}
        </Load>
      </SidePanel>
    </>
  );
}

function Job({ job, onLeave }: { job: JobSummary; onLeave: () => void }) {
  const known = job.done !== null && job.total !== null && job.total > 0;
  return (
    <li>
      <div className="app-job-head">
        {job.screenPath ? (
          <Link to={job.screenPath} onClick={onLeave}>
            {job.title}
          </Link>
        ) : (
          <span>{job.title}</span>
        )}
        <JobStatusLabel state={job.state} />
      </div>
      {job.state === 'running' && (
        <Progress
          label={
            job.secondsLeft === null ? 'Progress' : `About ${formatDuration(job.secondsLeft)} left`
          }
          value={known ? (job.done as number) / (job.total as number) : null}
          {...(known ? { detail: `${formatNumber(job.done)} of ${formatNumber(job.total)}` } : {})}
        />
      )}
      {job.reason && (
        <p>
          {job.reason} {job.nextStep}
        </p>
      )}
      <p className="nx-hint">{formatDateTime(job.changedAt)}</p>
    </li>
  );
}
