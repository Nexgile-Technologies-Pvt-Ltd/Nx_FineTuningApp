/** Words that the screens of this module share. */
import type { Schemas } from '@nexgile/api-client';
import { formatNumber, type Tone } from '@nexgile/ui';

export type Server = Schemas['ModelServer'];

export const STATES: Record<Server['state'], { tone: Tone; word: string }> = {
  starting: { tone: 'info', word: 'Starting' },
  ready: { tone: 'good', word: 'Ready' },
  draining: { tone: 'info', word: 'Finishing its last answers' },
  stopped: { tone: 'quiet', word: 'Stopped' },
  failed: { tone: 'bad', word: 'Failed' },
};

export const PURPOSES: Record<Server['purpose'], string> = {
  test_chat: 'Test chat',
  evaluation: 'Evaluation',
  production: 'Answers real users',
  guardrail: 'Checks texts for the guardrails',
};

export const ENGINES: Record<Server['engine'], string> = {
  llama_cpp: 'llama.cpp',
  mlx_lm: 'MLX',
  vllm: 'vLLM',
};

/** The mark of everything that no gate has released (DSK-9). */
export const NOT_RELEASED = 'Test, not released';

/** True while something changes by itself, so that the screen looks again. */
export function isMoving(server: Server): boolean {
  return server.state === 'starting' || server.state === 'draining';
}

export type Chat = Schemas['TestChat'];
export type ChatModel = Schemas['ChatModel'];
export type ChatTurn = Schemas['ChatTurn'];
export type ChatAnswer = Schemas['ChatAnswer'];
export type Side = 'tuned' | 'base';

export const SIDES: Record<Side, string> = { tuned: 'Tuned version', base: 'Base model' };

export const ANSWERS: Record<ChatAnswer['state'], { tone: Tone; word: string }> = {
  waiting: { tone: 'info', word: 'Waiting for its turn' },
  writing: { tone: 'info', word: 'Writing' },
  complete: { tone: 'good', word: 'Complete' },
  cut: { tone: 'warn', word: 'Cut at the length limit' },
  stopped: { tone: 'quiet', word: 'You stopped it' },
  failed: { tone: 'bad', word: 'No answer' },
};

/** What goes to the clipboard. The mark stays with the text, wherever it is pasted. */
export function copied(name: string, text: string): string {
  return `[${NOT_RELEASED}: ${name}]\n${text}`;
}

/** How fast an answer was, in one line. */
export function speed(answer: ChatAnswer): string | null {
  const { first_word_ms: first, duration_ms: total, output_tokens: tokens } = answer;
  if (first == null || total == null) return null;
  const seconds = (ms: number) =>
    `${formatNumber(Math.max(0.1, ms / 1000), { maximumFractionDigits: 1 })} s`;
  const all = tokens ? `${formatNumber(tokens)} tokens in ${seconds(total)}` : seconds(total);
  return `First word after ${seconds(first)}, ${all}`;
}

export type LiveLine = Schemas['LiveLine'];
export type LiveLineDetail = Schemas['LiveLineDetail'];
export type VersionSwitch = Schemas['VersionSwitch'];

export const SWITCHES: Record<VersionSwitch['state'], { tone: Tone; word: string }> = {
  waiting: { tone: 'info', word: 'Waiting for another switch' },
  needs_consent: { tone: 'warn', word: 'Waits for you' },
  starting: { tone: 'info', word: 'Loading the new version' },
  checking: { tone: 'info', word: 'Checking the new version' },
  done: { tone: 'good', word: 'Done' },
  failed: { tone: 'bad', word: 'Failed' },
};

/** True while a switch goes on by itself. */
export function isSwitching(change: VersionSwitch | null | undefined): boolean {
  return (
    change?.state === 'waiting' || change?.state === 'starting' || change?.state === 'checking'
  );
}

/** "Switch from v2 to v3", as one name for a change. */
export function nameOf(change: VersionSwitch): string {
  const from = change.from_name ? ` from ${change.from_name}` : '';
  return `${change.is_rollback ? 'Rollback' : 'Switch'}${from} to ${change.to_name}`;
}
