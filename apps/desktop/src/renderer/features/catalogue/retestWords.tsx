/** Words and small parts that the screens for tests of new base models share (CAT-7). */
import { formatBytes, formatDuration, formatMoney, StatusLabel, type Tone } from '@nexgile/ui';
import type { Money, Retest, RetestModel, RetestPlan } from './words';

export const RETEST_TOPIC = 'catalogue.retest';

export const OUTCOMES: Record<NonNullable<Retest['outcome']>, { tone: Tone; words: string }> = {
  keep: { tone: 'good', words: 'Keep the live version' },
  retune: { tone: 'info', words: 'Tune on a new base model' },
  stop_tuning: { tone: 'info', words: 'Tuning is not needed any more' },
};

const STATES: Record<Retest['state'], { tone: Tone; words: string }> = {
  asks: { tone: 'warn', words: 'Waits for your yes' },
  running: { tone: 'info', words: 'Running' },
  waiting: { tone: 'warn', words: 'Paused' },
  succeeded: { tone: 'good', words: 'Done' },
  failed: { tone: 'bad', words: 'No result' },
  cancelled: { tone: 'quiet', words: 'Stopped' },
};

export const isOpen = (test: Retest) => ['asks', 'running', 'waiting'].includes(test.state);

export function RetestLabel({ test }: { test: Retest }) {
  const { tone, words } = test.outcome ? OUTCOMES[test.outcome] : STATES[test.state];
  return <StatusLabel tone={tone}>{words}</StatusLabel>;
}

export const EVERY = { month: 'Every month', quarter: 'Every three months' } as const;

export function money(amount: Money | null | undefined): string {
  return amount ? formatMoney(Number(amount.amount_micros), amount.currency) : 'no data';
}

export function costWords(cost: RetestPlan['cost']): string {
  if (!cost.high) return 'Nobody knows it yet';
  if (Number(cost.high.amount_micros) === 0) return 'Nothing to pay';
  const same = cost.low?.amount_micros === cost.high.amount_micros;
  return cost.low && !same
    ? `Between ${money(cost.low)} and ${money(cost.high)}`
    : `About ${money(cost.high)}`;
}

export function timeWords(cost: RetestPlan['cost']): string {
  const { low_seconds: low, high_seconds: high } = cost;
  if (high === null) return 'Nobody knows it yet';
  return low !== null && low !== high
    ? `Between ${formatDuration(low)} and ${formatDuration(high)}`
    : `About ${formatDuration(high)}`;
}

export function loadWords(cost: RetestPlan['cost']): string {
  if (cost.download_bytes === null) return 'The size of a model is not known';
  return cost.download_bytes === 0
    ? 'Nothing, the files are here'
    : formatBytes(cost.download_bytes);
}

/** What the other tokenizer means for the training rows. */
export function tokenWords(tokens: RetestModel['tokens']): string | null {
  if (!tokens) return null;
  if (tokens.same_tokenizer) return 'It counts tokens like the base model of today.';
  const change =
    tokens.before && tokens.before !== tokens.after
      ? `The rows are ${Math.abs(Math.round((tokens.after / tokens.before - 1) * 100))}% ${
          tokens.after > tokens.before ? 'longer' : 'shorter'
        } in its tokens. `
      : '';
  return tokens.limit === tokens.limit_before
    ? `${change}The length limit stays ${tokens.limit.toLocaleString()} tokens.`
    : `${change}The length limit goes from ${tokens.limit_before.toLocaleString()} to ${tokens.limit.toLocaleString()} tokens.`;
}
