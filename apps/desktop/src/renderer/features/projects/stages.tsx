/** The words and symbols for the state of a stage and of a run. */
import type { Schemas } from '@nexgile/api-client';
import { type IconName, StatusLabel, type Tone } from '@nexgile/ui';

export type StageView = Schemas['StageView'];
export type StageState = StageView['state'];
export type Outcome = Schemas['LineRunView']['outcome'];

interface Look {
  tone: Tone;
  icon: IconName;
  words: string;
}

export const STATES: Record<StageState, Look> = {
  not_started: { tone: 'quiet', icon: 'stateNone', words: 'Not started' },
  waiting: { tone: 'quiet', icon: 'stateWaiting', words: 'Waiting' },
  running: { tone: 'info', icon: 'stateRunning', words: 'Running' },
  needs_attention: { tone: 'warn', icon: 'stateWarn', words: 'Needs attention' },
  failed: { tone: 'bad', icon: 'stateBad', words: 'Failed' },
  done: { tone: 'good', icon: 'stateGood', words: 'Done' },
  out_of_date: { tone: 'warn', icon: 'stateStale', words: 'Out of date' },
  not_available: { tone: 'quiet', icon: 'stateOff', words: 'Not available' },
};

export const OUTCOMES: Record<Outcome, Look> = {
  started: { tone: 'info', icon: 'stateRunning', words: 'Running' },
  succeeded: { tone: 'good', icon: 'stateGood', words: 'Succeeded' },
  failed: { tone: 'bad', icon: 'stateBad', words: 'Failed' },
  cancelled: { tone: 'quiet', icon: 'stateOff', words: 'Cancelled' },
  interrupted: { tone: 'warn', icon: 'statePaused', words: 'Interrupted' },
  info: { tone: 'quiet', icon: 'stateInfo', words: 'Note' },
};

export function StateLabel({ look }: { look: Look }) {
  return (
    <StatusLabel tone={look.tone} icon={look.icon}>
      {look.words}
    </StatusLabel>
  );
}
