/** Moving a task from one model to another in steps: types and words. */
import type { Schemas } from '@nexgile/api-client';
import { formatDateTime, formatNumber, NO_VALUE, plural, type Tone } from '@nexgile/ui';

export type Move = Schemas['RolloutView'];
export type MoveStep = Schemas['RolloutStepView'];
export type Choices = Schemas['RolloutChoices'];

export const isActive = (move: Move) => move.state === 'running' || move.state === 'held';

export function stateOf(move: Move): { tone: Tone; words: string } {
  if (move.is_starting) return { tone: 'info', words: 'The model starts' };
  if (move.state === 'held') return { tone: 'warn', words: 'On hold' };
  if (move.state === 'finished') return { tone: 'good', words: 'Finished' };
  if (move.state === 'taken_back') return { tone: 'quiet', words: 'Taken back' };
  if (move.next_percent === null) return { tone: 'info', words: 'Last step' };
  return { tone: 'good', words: 'Under way' };
}

export const STEP_STATES: Record<MoveStep['state'], { tone: Tone; words: string }> = {
  done: { tone: 'quiet', words: 'Done' },
  now: { tone: 'info', words: 'Now' },
  later: { tone: 'quiet', words: 'Later' },
  left_out: { tone: 'quiet', words: 'Left out' },
};

export function percentWords(value: number | null | undefined): string {
  if (value === null || value === undefined) return NO_VALUE;
  return `${formatNumber(value, { maximumFractionDigits: 1 })}%`;
}

/** What a step waits for, for example "82 more requests, and not before 14:05". */
export function missingWords(move: Move): string {
  const parts = [];
  if (move.missing_requests > 0) {
    parts.push(plural(move.missing_requests, 'more request', 'more requests'));
  }
  if (move.earliest_next && Date.parse(move.earliest_next) > Date.now()) {
    parts.push(`not before ${formatDateTime(move.earliest_next)}`);
  }
  return parts.join(', and ');
}

export function minimumWords(step: MoveStep): string {
  const parts = [];
  if (step.min_minutes > 0) parts.push(plural(step.min_minutes, 'minute', 'minutes'));
  if (step.min_requests > 0) parts.push(plural(step.min_requests, 'request', 'requests'));
  return parts.join(', ') || 'None';
}
