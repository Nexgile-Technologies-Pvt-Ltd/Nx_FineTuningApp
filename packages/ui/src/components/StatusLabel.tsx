import type { ReactNode } from 'react';

import { cx } from '../lib/cx';
import { Icon, type IconName } from './Icon';

export type Tone = 'good' | 'warn' | 'bad' | 'info' | 'quiet';

const TONE_ICON: Record<Tone, IconName> = {
  good: 'stateGood',
  warn: 'stateWarn',
  bad: 'stateBad',
  info: 'stateInfo',
  quiet: 'stateNone',
};

/** A state as a symbol and a word. The colour only repeats what they say. */
export function StatusLabel(props: { tone: Tone; icon?: IconName; children: ReactNode }) {
  return (
    <span className={cx('nx-status', `nx-tone-${props.tone}`)}>
      <Icon name={props.icon ?? TONE_ICON[props.tone]} />
      <span>{props.children}</span>
    </span>
  );
}

/** The job states of docs/architecture.md. */
export type JobState = 'queued' | 'running' | 'paused' | 'succeeded' | 'failed' | 'cancelled';

const JOB: Record<JobState, { tone: Tone; icon: IconName; words: string }> = {
  queued: { tone: 'quiet', icon: 'stateWaiting', words: 'Queued' },
  running: { tone: 'info', icon: 'stateRunning', words: 'Running' },
  paused: { tone: 'warn', icon: 'statePaused', words: 'Paused' },
  succeeded: { tone: 'good', icon: 'stateGood', words: 'Done' },
  failed: { tone: 'bad', icon: 'stateBad', words: 'Failed' },
  cancelled: { tone: 'quiet', icon: 'stateOff', words: 'Cancelled' },
};

export function JobStatusLabel(props: { state: JobState }) {
  const job = JOB[props.state];
  return (
    <StatusLabel tone={job.tone} icon={job.icon}>
      {job.words}
    </StatusLabel>
  );
}

/**
 * Whether a source, a model or a target works without a connection (DSK-4). All
 * screens say it with these words.
 */
export function PlaceLabel(props: { local: boolean }) {
  return (
    <StatusLabel tone="quiet" icon={props.local ? 'computer' : 'cloud'}>
      {props.local ? 'On this computer' : 'Needs a connection'}
    </StatusLabel>
  );
}

export function Progress(props: {
  label: string;
  /** From 0 to 1. Leave it out when the end is not known. */
  value?: number | null;
  /** For example "1,200 of 4,000 files". */
  detail?: string;
}) {
  const known = typeof props.value === 'number' && Number.isFinite(props.value);
  const percent = known ? Math.round(Math.min(1, Math.max(0, props.value as number)) * 100) : null;
  return (
    <div className="nx-progress">
      <div className="nx-progress-text">
        <span>{props.label}</span>
        <span>{props.detail ?? (percent === null ? 'Working' : `${percent}%`)}</span>
      </div>
      <progress
        aria-label={props.label}
        max={100}
        {...(percent === null ? {} : { value: percent })}
      />
    </div>
  );
}
