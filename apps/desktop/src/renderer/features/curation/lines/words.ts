import type { Schemas } from '@nexgile/api-client';
import { formatNumber, formatShare } from '@nexgile/ui';

export type Line = Schemas['MapLine'];
export type LineTerm = Schemas['MapLineTerm'];
export type Conflict = Schemas['MapConflict'];
export type Plan = Schemas['MapTrialPlan'];
export type Trial = Schemas['MapTrial'];
export type Side = Schemas['MapTrialSide'];
type Difference = Schemas['MapDifference'];
type Tone = 'good' | 'warn' | 'bad' | 'info' | 'quiet';

export const BASE = '/api/v1/curation/map/lines/{line_id}';

export const GAPS = { pairs: 'Few pairs', cases: 'Few test cases' } as const;

export const STATES: Record<Trial['state'], { label: string; tone: Tone }> = {
  running: { label: 'Running', tone: 'info' },
  waiting: { label: 'Waits for you', tone: 'warn' },
  done: { label: 'Done', tone: 'good' },
  failed: { label: 'No comparison', tone: 'bad' },
  cancelled: { label: 'Stopped', tone: 'quiet' },
};

export const STEPS: Record<Trial['step'], string> = {
  passages: 'Choose passages',
  pairs: 'Write new pairs',
  datasets: 'Check and freeze both datasets',
  training: 'Train both models',
  tests: 'Test both models',
};

export const VERDICTS: Record<
  NonNullable<Trial['verdict']>,
  { title: string; tone: 'good' | 'warn' | 'info' }
> = {
  helps: { title: 'The map helps this model line.', tone: 'good' },
  mixed: { title: 'The map helps in one place and harms in another. You decide.', tone: 'warn' },
  not_clear: { title: 'The difference is not clear, so the map stays off.', tone: 'info' },
  harms: { title: 'The model with the map is worse, so the map stays off.', tone: 'warn' },
};

export const SIDES: Record<Side['side'], string> = {
  with_map: 'With the map',
  without_map: 'Without the map',
};

export const DIFFERENCES: Record<Difference['difference'], { label: string; tone: Tone }> = {
  better: { label: 'Better with the map', tone: 'good' },
  worse: { label: 'Worse with the map', tone: 'bad' },
  no_clear_difference: { label: 'No clear difference', tone: 'quiet' },
  not_enough_cases: { label: 'Not enough cases', tone: 'warn' },
  not_comparable: { label: 'Not comparable', tone: 'warn' },
};

export function isOpen(trial: Trial | undefined): boolean {
  return trial?.state === 'running' || trial?.state === 'waiting';
}

/** "90% (86% to 93%)": the share alone would look more certain than it is. */
export function rateText(side: Side): string {
  if (side.rate === null) return '–';
  const range =
    side.low === null || side.high === null
      ? ''
      : ` (${formatShare(side.low)} to ${formatShare(side.high)})`;
  return `${formatShare(side.rate)}${range}`;
}

/** In percentage points, with the range that the true difference lies in. */
export function changeText({ change, low, high }: Difference): string {
  if (change === null) return '–';
  const range = low === null || high === null ? '' : ` (${points(low)} to ${points(high)})`;
  return `${points(change)} points${range}`;
}

function points(share: number): string {
  const value = Math.round(share * 1000) / 10;
  return `${value > 0 ? '+' : ''}${formatNumber(value)}`;
}
