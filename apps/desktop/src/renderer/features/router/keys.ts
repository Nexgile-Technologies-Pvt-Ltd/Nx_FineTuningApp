/** Keys of agents: types and words. */
import type { Schemas } from '@nexgile/api-client';
import { NO_VALUE, parseNumber, plural, type Tone } from '@nexgile/ui';
import { money } from './prices';

export type Key = Schemas['KeyInfo'];
export type KeyUse = Schemas['KeyUseView'];
export type Issued = Schemas['IssuedKey'];
export type Budget = Schemas['BudgetView'];

/** The period of the numbers beside each key. */
export const USE_DAYS = 30;

/** How long an old and a new key work together, in hours. */
export const OVERLAPS = [
  { value: '0', label: 'Not at all: it ends now' },
  { value: '1', label: 'For one hour' },
  { value: '24', label: 'For one day' },
  { value: '168', label: 'For one week' },
  { value: '720', label: 'For 30 days' },
];

export function keyState(
  key: Key,
  now = Date.now(),
): { tone: Tone; words: string; works: boolean } {
  if (key.revoked_at) return { tone: 'quiet', words: 'Taken back', works: false };
  if (key.expires_at && Date.parse(key.expires_at) <= now) {
    return { tone: 'warn', words: 'Ended', works: false };
  }
  return { tone: 'good', words: 'Works', works: true };
}

export function limitWords(key: Key): string {
  const parts = [];
  if (key.requests_per_minute !== null) {
    parts.push(plural(key.requests_per_minute, 'request', 'requests'));
  }
  if (key.tokens_per_minute !== null) {
    parts.push(plural(key.tokens_per_minute, 'token', 'tokens'));
  }
  const limits = parts.length > 0 ? [`${parts.join(' and ')} a minute`] : [];
  if (key.expensive_per_hour !== null) {
    limits.push(
      `${plural(key.expensive_per_hour, 'request', 'requests')} an hour to expensive models`,
    );
  }
  return limits.length > 0 ? limits.join(', ') : 'None';
}

/** Two currencies are never added up. */
export function costWords(use: KeyUse): string {
  return use.costs.length > 0 ? use.costs.map(money).join(' and ') : NO_VALUE;
}

export const toLimit = (text: string) => (text.trim() ? parseNumber(text) : null);

export function limitProblem(text: string): string | null {
  const value = toLimit(text);
  if (!text.trim() || (value !== null && Number.isInteger(value) && value >= 1)) return null;
  return 'Enter a whole number from 1 on, or leave it empty for no limit.';
}

export function budgetState(budget: Budget): { tone: Tone; words: string } {
  if (budget.percent_used >= 100) return { tone: 'bad', words: 'Used up' };
  if (budget.when_reached !== 'stop' && budget.percent_used >= budget.switch_at_percent) {
    return { tone: 'warn', words: `Only ${budget.cheaper_model} now` };
  }
  if (budget.percent_used >= 80) return { tone: 'warn', words: 'Nearly used up' };
  return { tone: 'good', words: 'Within the budget' };
}
