/** What the states of the engine are called on the screens. */
import type { Schemas } from '@nexgile/api-client';
import type { Tone } from '@nexgile/ui';

export type Agent = Schemas['AgentView'];
export type SpeaksFor = NonNullable<Agent['speaks_for']>;
export type Gateway = Schemas['GatewayStatus'];
export type Model = Schemas['RoutedModelView'];
export type ModelKind = Model['target']['kind'];

export const GATEWAY_STATES: Record<Gateway['state'], { tone: Tone; words: string }> = {
  running: { tone: 'good', words: 'Running' },
  starting: { tone: 'info', words: 'Starting' },
  stopped: { tone: 'quiet', words: 'Stopped' },
  port_taken: { tone: 'bad', words: 'Port taken' },
  failed: { tone: 'bad', words: 'Not running' },
};

export const KINDS: Record<ModelKind, string> = {
  tuned: 'Tuned',
  open: 'General open',
  frontier: 'Frontier',
};

/** Times of a few milliseconds need one decimal place. */
export function milliseconds(value: number | null | undefined): string {
  if (value === null || value === undefined) return 'Not measured yet';
  return `${new Intl.NumberFormat(undefined, { maximumFractionDigits: 1 }).format(value)} ms`;
}
