/** Words that the screens of this module share. */
import type { Schemas } from '@nexgile/api-client';
import { formatNumber, type Tone } from '@nexgile/ui';

export type Server = Schemas['ModelServer'];

export const STATES: Record<Server['state'], { tone: Tone; word: string }> = {
  starting: { tone: 'info', word: 'Starting' },
  ready: { tone: 'good', word: 'Ready' },
  draining: { tone: 'info', word: 'Finishing its last answers' },
  sleeping: { tone: 'quiet', word: 'Asleep' },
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
  other: 'A server of its own',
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

export type VersionBuilds = Schemas['VersionBuilds'];
export type VersionForm = Schemas['FormOfVersion'];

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

export type Copies = Schemas['LineScaling'];

export function isOverLimit({ p95_ms: slow, limits: { limit_ms: limit } }: Copies): boolean {
  return slow != null && limit != null && slow > limit;
}

export type Guardrails = Schemas['Guardrails'];
export type LineGuardrails = Schemas['LineGuardrails'];
export type GuardRule = Schemas['GuardRule'];
export type GuardAction = Schemas['GuardAction'];
export type GuardDirection = Schemas['GuardDirection'];

export const MODES: Record<Schemas['GuardMode'], { tone: Tone; word: string; hint: string }> = {
  off: { tone: 'quiet', word: 'Off', hint: 'No rule is checked.' },
  test: {
    tone: 'info',
    word: 'Test',
    hint: 'Every rule is checked, and nothing is changed or stopped. The list below shows what would have happened.',
  },
  on: { tone: 'good', word: 'On', hint: 'Every rule is checked and does what it says.' },
};

export const RULE_KINDS: Record<GuardRule['kind'], string> = {
  words: 'Words from a list',
  ready: 'Personal data or a secret',
  pattern: 'A pattern',
  model: 'Ask a small model',
};

export const READY: Record<Schemas['ReadyFinder'], string> = {
  email: 'Email addresses',
  phone: 'Phone numbers that begin with +',
  card: 'Card numbers',
  iban: 'Bank accounts (IBAN)',
  secret: 'Private keys and access tokens',
};

/** What a rule does, what it did, and what it would have done in a test. */
export const ACTIONS: Record<
  GuardAction,
  { does: string; now: string; did: string; would: string }
> = {
  block: { does: 'Stop it', now: 'stops it', did: 'Stopped', would: 'Would have been stopped' },
  redact: {
    does: 'Remove the words',
    now: 'removes the words',
    did: 'Words removed',
    would: 'Words would have gone',
  },
  warn: { does: 'Warn', now: 'warns', did: 'Warned', would: 'Would have warned' },
  log: { does: 'Only log it', now: 'logs it', did: 'Logged', would: 'Would have been logged' },
};

export const DIRECTIONS: Record<GuardDirection, string> = {
  question: 'Question',
  answer: 'Answer',
};

/** “Questions and answers”. */
export function placesOf(rule: Pick<GuardRule, 'applies_to'>): string {
  if (rule.applies_to.length > 1) return 'Questions and answers';
  return rule.applies_to[0] === 'question' ? 'Questions' : 'Answers';
}

export type OutsidePlace = Schemas['OutsidePlace'];
export type OutsideCopy = Schemas['VersionOutside'];

export const PLACES: Record<OutsidePlace['kind'], string> = {
  bedrock: 'Amazon Bedrock',
  sagemaker: 'Amazon SageMaker',
  kubernetes: 'Kubernetes cluster',
};

/** Where a copy is, beside “answers” and “does not answer”. */
export const COPY_STATES: Record<OutsideCopy['state'], { tone: Tone; word: string }> = {
  sending: { tone: 'info', word: 'On its way' },
  ready: { tone: 'good', word: 'Answers' },
  failed: { tone: 'bad', word: 'Does not run there' },
  removing: { tone: 'info', word: 'Being removed' },
  left: { tone: 'warn', word: 'Not completely removed' },
  removed: { tone: 'quiet', word: 'Removed' },
};

export function copyState(copy: OutsideCopy): { tone: Tone; word: string } {
  if (copy.state === 'ready' && !copy.answers) return { tone: 'bad', word: 'Closed' };
  return COPY_STATES[copy.state];
}
