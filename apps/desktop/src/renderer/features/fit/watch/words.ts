/** The words for what has changed since an answer, and for a tuned model that is live. */
import type { Schemas } from '@nexgile/api-client';
import type { Tone } from '@nexgile/ui';

export type Check = Schemas['FitCheck'];
export type Watch = Schemas['FitWatch'];
export type Alert = Schemas['FitAlert'];
export type Advice = Schemas['FitAdvice'];
export type Baseline = Schemas['FitBaseline'];
export type Watched = Schemas['FitWatchedValue'];

/** What the app publishes when an answer, a check or a baseline is new. */
export const TOPICS = ['fit.line_checked', 'fit.verdict_decided', 'fit.baseline_frozen'];

export const ADVICE: Record<Advice['outcome'], { label: string; tone: Tone }> = {
  keep: { label: 'Keep it', tone: 'good' },
  retire: { label: 'Retire it', tone: 'bad' },
  keep_for_reason: { label: 'Keep it for its reason', tone: 'warn' },
  unknown: { label: 'Not known', tone: 'quiet' },
};

/** "+12%", "−50%", or nothing when it did not move or is no number. */
export function moved(percent: number | null): string {
  if (percent === null) return '';
  const size = Math.abs(percent);
  if (size === 0) return 'none';
  const shown = size < 1 ? 'less than 1%' : `${Math.round(size)}%`;
  return percent < 0 ? `${shown} less` : `${shown} more`;
}
