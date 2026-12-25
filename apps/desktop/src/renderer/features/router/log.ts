/** What the decision log is called on the screen. */
import type { Schemas } from '@nexgile/api-client';
import { formatDuration, NO_VALUE, type Tone } from '@nexgile/ui';
import { milliseconds } from './words';

export type LogEntry = Schemas['LogEntryView'];
export type LogDetails = Schemas['LogEntryDetails'];
export type LogState = Schemas['LogStateView'];
export type Outcome = LogEntry['result'];

export const OUTCOMES: Record<Outcome, { tone: Tone; words: string }> = {
  answered: { tone: 'good', words: 'Answered' },
  answered_by_fallback: { tone: 'warn', words: 'Answered by another model' },
  refused: { tone: 'info', words: 'Refused' },
  failed: { tone: 'bad', words: 'Failed' },
  interrupted: { tone: 'bad', words: 'Broke off' },
  cancelled: { tone: 'quiet', words: 'Caller hung up' },
};

const ERRORS: Record<string, string> = {
  'router.all_models_failed': 'Every model that was allowed failed.',
  'router.answer_not_readable': 'The model sent something that is not an answer.',
  'router.answer_too_large': 'The answer was larger than the limit.',
  'router.check_failed': 'The rules could not be checked, so no model got the request.',
  'router.gateway_stopped': 'The gateway stopped while the model was answering.',
  'router.internal_error': 'The gateway had an error of its own.',
  'router.model_broke_off': 'The model stopped before its answer was complete.',
  'router.model_busy': 'The model took no more requests.',
  'router.model_failed': 'The model answered with an error.',
  'router.model_key_missing': 'The gateway had no key for the model service.',
  'router.model_key_refused': 'The model service did not accept our key.',
  'router.model_missing': 'The request did not name a model.',
  'router.model_not_found': 'The service does not know this model.',
  'router.model_refused_request': 'The model did not accept the request.',
  'router.model_stopped': 'The model sent nothing more.',
  'router.model_too_slow': 'The model did not start to answer in time.',
  'router.model_unreachable': 'The gateway could not reach the model.',
  'router.no_model': 'The agent had no model.',
  'router.no_model_allowed': 'No model was allowed for this request.',
  'router.request_not_readable': 'The request was not readable.',
  'router.request_too_long': 'The request was longer than the model can read.',
  'router.request_too_large': 'The request was larger than the limit.',
  'router.request_too_slow': 'The request did not arrive in time.',
  'router.time_limit': 'The time for the whole request was over.',
  'router.time_limit_not_valid': 'The request named a time limit that is not a number.',
  'router.agent_unknown': 'The gateway in front named an agent that it may not speak for.',
  'router.agent_is_no_gateway': 'The agent named another agent, but it is no gateway.',
  'router.signature_missing': 'The gateway in front named an agent without a signature.',
  'router.signature_refused': 'The signature of the gateway in front did not fit.',
  'router.signature_too_old': 'The clock of the gateway in front was too far away.',
  'router.budget_reached': 'A budget did not allow a request that costs money.',
  'router.key_expensive_limit':
    'The key had used up its limit for expensive models, and no other model was allowed.',
  'router.request_above_token_limit':
    'The request alone was larger than the token limit of the key.',
  'router.too_many_requests': 'More requests came in a minute than the key allows.',
  'router.too_many_tokens': 'More tokens came in a minute than the key allows.',
  'router.task_not_allowed': 'The key of the agent was not for this task.',
};

/** A code that this version of the app does not know is better than nothing. */
export const errorWords = (code: string) => ERRORS[code] ?? code;

export function taskWords(entry: LogEntry): string {
  return entry.task ?? (entry.unknown_task ? 'Not known to the policy' : 'Not recognised');
}

export function timeWords(ms: number | null): string {
  if (ms === null) return NO_VALUE;
  return ms < 10_000 ? milliseconds(ms) : formatDuration(ms / 1000);
}

/** The parts of a decision that come from the request. Texts are never among them. */
export const DETAILS: Record<string, string> = {
  passed_on_by: 'Passed on by',
  data_class: 'Data class',
  region: 'Region',
  user_group: 'User group',
  has_tools: 'Offers tools',
  request_tokens: 'Length of the request, estimated in tokens',
  max_output_tokens: 'Longest answer allowed, in tokens',
};

export const PERIODS = [
  { value: '1', label: 'Last 24 hours', hours: 24 },
  { value: '7', label: 'Last 7 days', hours: 7 * 24 },
  { value: '30', label: 'Last 30 days', hours: 30 * 24 },
  { value: '', label: 'Any time', hours: null },
] as const;

export type Period = (typeof PERIODS)[number]['value'];

/** The start of a period, or null for all entries. */
export function startOf(period: Period, now = new Date()): string | null {
  const hours = PERIODS.find((entry) => entry.value === period)?.hours ?? null;
  return hours === null ? null : new Date(now.getTime() - hours * 3_600_000).toISOString();
}
