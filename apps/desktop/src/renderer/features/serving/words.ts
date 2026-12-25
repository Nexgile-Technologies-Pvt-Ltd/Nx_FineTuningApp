/** Words that the screens of this module share. */
import type { Schemas } from '@nexgile/api-client';
import type { Tone } from '@nexgile/ui';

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
