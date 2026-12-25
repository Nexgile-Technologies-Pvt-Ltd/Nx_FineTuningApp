/** The words for what goes along and for how far it is. */
import type { Tone } from '@nexgile/ui';
import type { Plan, Sending } from './requests';

type Part = Plan['parts'][number];

const PARTS: Record<Part['kind'], string> = {
  adapter: 'The adapter, which is the trained part of the model',
  model: 'The model',
  base: 'The base model',
  dataset: 'Training rows',
  tests: 'Open test cases',
  evaluation: 'Results of the tests',
  settings: 'Settings of the training',
  guide: 'Guide and licences',
};

export const partWords = ({ kind, name }: Pick<Part, 'kind' | 'name'>): string =>
  name ? `${PARTS[kind]}: ${name}` : PARTS[kind];

const STATES: Record<string, { words: string; tone: Tone }> = {
  sending: { words: 'On its way', tone: 'info' },
  stopped: { words: 'Stopped', tone: 'bad' },
  arrived: { words: 'Arrived', tone: 'good' },
  given_up: { words: 'Given up', tone: 'quiet' },
};

export const stateWords = ({ state }: Pick<Sending, 'state'>): { words: string; tone: Tone } =>
  STATES[state] ?? { words: state, tone: 'quiet' };
