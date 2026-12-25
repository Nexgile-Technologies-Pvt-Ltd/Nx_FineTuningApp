/** Alerts about the share of expensive models: types and words (RTR-17). */
import type { Schemas } from '@nexgile/api-client';
import { formatDateTime, formatNumber, plural, type Tone } from '@nexgile/ui';

export type Alerts = Schemas['ShareAlertsView'];
export type Alert = Schemas['ShareAlertView'];
export type AlertKey = Schemas['ShareAlertKey'];

export const STATES: Record<Alert['state'], { tone: Tone; words: string }> = {
  open: { tone: 'warn', words: 'Open' },
  expected: { tone: 'good', words: 'Expected' },
  misuse: { tone: 'bad', words: 'Misuse' },
  watched: { tone: 'quiet', words: 'Was expected, watched again' },
};

export const percent = (value: number) => `${Math.round(value)}%`;

const taskName = (task: string | null) => (task ? `the task “${task}”` : 'no known task');

export const keyName = (key: AlertKey) => `${key.agent_name}, key …${key.ending}`;

/** What it is about, for a table. */
export function subjectOf(alert: Alert): string {
  if (alert.kind === 'passage') return `A repeated passage, ${taskName(alert.task)}`;
  if (alert.key) return keyName(alert.key);
  if (alert.scope === 'task') return `Requests with ${taskName(alert.task)}`;
  return alert.scope === 'key' ? 'A key that is gone' : 'All requests';
}

export function titleOf(alert: Alert): string {
  if (alert.kind === 'passage') {
    return `The same passage repeats in questions that count as hard cases (${taskName(alert.task)})`;
  }
  return `More requests than usual go to expensive models: ${subjectOf(alert)}`;
}

/** The numbers in one sentence. */
export function numbersOf(alert: Alert): string {
  const { requests, expensive } = alert;
  if (alert.kind === 'passage') {
    return `It stood in at least ${plural(requests, 'question', 'questions')}, and ${formatNumber(expensive)} of them had the sign of a hard case.`;
  }
  const usual = alert.is_new
    ? `There were too few before to say what is usual here. Of all requests, it is ${percent(alert.usual_percent)}.`
    : `Usual is ${percent(alert.usual_percent)}.`;
  return `${percent(alert.percent)} of ${plural(requests, 'request', 'requests')} went to an expensive model. ${usual}`;
}

export function timeOf(alert: Alert): string {
  const since = `Since ${formatDateTime(alert.began_at)}, found at ${formatDateTime(alert.found_at)}.`;
  if (alert.ended_at === null) return `${since} It goes on.`;
  const end =
    alert.kind === 'passage' ? 'It was last seen at' : 'The share is back at the usual one since';
  return `${since} ${end} ${formatDateTime(alert.ended_at)}.`;
}

/** So many of the requests looked at point to a cause. */
const MOST = 0.5;

/** What may have caused it, the likeliest first. Only what the log says, no guess. */
export function causesOf(alert: Alert): string[] {
  const { causes } = alert;
  const all = causes.looked_at;
  const isPassage = alert.kind === 'passage';
  const requests = isPassage
    ? plural(all, 'request with it', 'requests with it')
    : plural(all, 'expensive request', 'expensive requests');
  const of = (count: number) => `${formatNumber(count)} of the last ${requests}`;
  const isMost = (count: number) => all > 0 && count >= MOST * all;
  const found: string[] = [];
  if (causes.move) {
    const { task, to_name, percent: share } = causes.move;
    found.push(
      `The move of “${task}” to “${to_name}” went to ${share}% of the requests shortly before.`,
    );
  }
  if (causes.policy_number !== null) {
    found.push(`Version ${causes.policy_number} of the policy became active shortly before.`);
  }
  if (isMost(causes.fallbacks)) {
    found.push(`In ${of(causes.fallbacks)}, another model had failed before.`);
  }
  const [user] = causes.users;
  if (user && isMost(user.requests)) {
    found.push(`One user behind the agent made ${of(user.requests)}.`);
  }
  if (alert.scope !== 'key' && causes.keys.length > 0) {
    const names = causes.keys.map((one) => `${keyName(one.key)} (${one.requests})`);
    found.push(`Most of the last ${requests} came from: ${names.join('; ')}.`);
  }
  if (alert.scope !== 'task' && causes.tasks.length > 0) {
    const names = causes.tasks.map((one) => `${one.name || 'no known task'} (${one.requests})`);
    found.push(`Their tasks: ${names.join('; ')}.`);
  }
  if (isMost(causes.hard_cases)) {
    found.push(`A rule for hard cases sent up ${of(causes.hard_cases)}.`);
  }
  return found;
}

/** The key that a limit would help with: the one of the alert, or the one behind the most. */
export function keyToLimit(alert: Alert): AlertKey | null {
  const [first] = alert.causes.keys;
  const isMost = first !== undefined && first.requests >= MOST * alert.causes.looked_at;
  const key = alert.key ?? (isMost ? first.key : null);
  return key?.is_working ? key : null;
}

/** Where the log shows these requests. */
export function logPath(alert: Alert): string {
  const query = new URLSearchParams();
  const key = alert.key ?? keyToLimit(alert);
  if (key) query.set('agent', key.agent_id);
  if (alert.task) query.set('task', alert.task);
  const [user] = alert.causes.users;
  if (user && user.requests >= MOST * alert.causes.looked_at) query.set('user', user.name);
  const text = query.toString();
  return text ? `/router/log?${text}` : '/router/log';
}
