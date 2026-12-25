/** What the tray, the small window, the questions and the notifications say about jobs. */
import { APP_NAME } from '../folders';
import { safeRoute } from '../shell/pages';
import { isWorking, type Job } from './watcher';

/** How far a job is, from 0 to 1, or null when it cannot say. */
export function share(job: Job): number | null {
  const [done, total] = [Number(job.done ?? 0), Number(job.total ?? 0)];
  return total > 0 ? Math.min(1, done / total) : null;
}

export function percent(job: Job): string | null {
  const part = share(job);
  return part === null ? null : `${Math.floor(part * 100)}%`;
}

export function duration(seconds: number): string {
  const minutes = Math.round(seconds / 60);
  if (minutes < 1) return 'less than a minute';
  if (minutes < 60) return count(minutes, 'minute');
  const hours = Math.floor(minutes / 60);
  const rest = minutes % 60;
  if (hours >= 24 || rest === 0) return count(Math.round(minutes / 60), 'hour');
  return `${count(hours, 'hour')} ${count(rest, 'minute')}`;
}

export const count = (number: number, word: string): string =>
  `${number} ${word}${number === 1 ? '' : 's'}`;

/** A title may come from a customer's file, so it cannot fill the screen or break a line. */
export function short(title: string, most = 60): string {
  const line = title.replace(/[\s\p{Cc}]+/gu, ' ').trim();
  return line.length > most ? `${line.slice(0, most - 1).trimEnd()}…` : line;
}

/** One line for a job, for example `Train Claims: 42%, about 3 hours left`. */
export function line(job: Job): string {
  const title = short(job.title);
  if (job.stopping) return `${title}: stopping`;
  if (job.state === 'queued') return `${title}: waiting`;
  if (job.state === 'paused') return `${title}: paused`;
  const parts = [
    percent(job),
    job.seconds_left === null ? null : `about ${duration(job.seconds_left)} left`,
  ].filter((part) => part !== null);
  return parts.length > 0 ? `${title}: ${parts.join(', ')}` : `${title}: working`;
}

/** For the tray and the small window. */
export function summary(jobs: readonly Job[]): string {
  const working = jobs.filter(isWorking);
  const [first] = working;
  if (!first) return jobs.length > 0 ? `${count(jobs.length, 'job')} paused` : 'No job is working';
  if (working.length === 1) return line(first);
  return `${count(working.length, 'job')} working`;
}

export interface Question {
  message: string;
  detail: string;
  /** In this order: go on in the background, pause, stop. */
  buttons: [string, string, string];
}

export function quitQuestion(jobs: readonly Job[], hasTray: boolean): Question {
  const where = hasTray ? 'an icon beside the clock' : 'a small window';
  return question(
    jobs,
    [
      `Keep running: the window closes, and ${where} shows the progress.`,
      'Pause and quit: the work goes on from its last saved point when you open the app again.',
      'Stop and quit: the work ends for good.',
    ],
    ['Keep running', 'Pause and quit', 'Stop and quit'],
  );
}

export const installQuestion = (jobs: readonly Job[], version: string): Question =>
  question(
    jobs,
    [
      `Install later: the work goes on, and version ${version} is installed when you quit the app.`,
      'Pause and install: the app closes, and the work goes on from its last saved point in the new version.',
      'Stop and install: the work ends for good.',
    ],
    ['Install later', 'Pause and install', 'Stop and install'],
  );

function question(
  jobs: readonly Job[],
  choices: readonly string[],
  buttons: Question['buttons'],
): Question {
  const working = jobs.filter(isWorking);
  const [first] = working;
  const one = working.length === 1 && first;
  const lost = working.filter((job) => !job.can_pause && job.state === 'running');
  return {
    message: one
      ? `“${short(one.title)}” is still working.`
      : `${count(working.length, 'job')} are still working.`,
    detail: [
      ...choices,
      ...(lost.length > 0
        ? [`Cannot pause, so its work is lost when the app quits: ${names(lost)}.`]
        : []),
    ].join('\n\n'),
    buttons,
  };
}

export function names(jobs: readonly Job[]): string {
  const shown = jobs.slice(0, 3).map((job) => `“${short(job.title)}”`);
  if (jobs.length > shown.length) shown.push(`${jobs.length - shown.length} more`);
  return shown.join(', ');
}

/** A job that ended sooner than this was watched by the user, or it was too small to tell. */
const WORTH_TELLING = 30;

/** What to say when a job ended or waits for an answer, or null when it is not worth it. */
export function news(job: Job): { title: string; body: string } | null {
  const title = short(job.title);
  const why = [job.reason, job.next_step].filter(Boolean).join(' ');
  switch (job.state) {
    case 'succeeded':
      if (job.seconds < WORTH_TELLING) return null;
      return { title: `${title} is finished`, body: `It took ${duration(job.seconds)}.` };
    case 'failed':
      return { title: `${title} has failed`, body: why || `Open ${APP_NAME} to see why.` };
    case 'paused':
      return { title: `${title} needs a decision`, body: why };
    default:
      return null;
  }
}

/** The screen that shows a job. Those without one open in the list of jobs, on any screen. */
export const jobRoute = (job: Job): string =>
  safeRoute(job.screen_path ?? `/?job=${encodeURIComponent(job.id)}`);

export const lowBattery = (jobs: readonly Job[]): { title: string; body: string } => ({
  title: 'Paused, because the battery is nearly empty',
  body: `${names(jobs)}. The work goes on when the computer is plugged in.`,
});

export const pluggedIn = (jobs: readonly Job[]): { title: string; body: string } => ({
  title: 'The computer is plugged in again',
  body: `These go on: ${names(jobs)}.`,
});
