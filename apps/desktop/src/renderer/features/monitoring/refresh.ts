/** The words for a refresh, which rebuilds a model when its documents change (MON-4). */
import type { Schemas } from '@nexgile/api-client';
import type { Tone } from '@nexgile/ui';

export type Refresh = Schemas['Refresh'];
export type RefreshWatch = Schemas['RefreshWatch'];
export type RefreshPlan = Schemas['RefreshPlan'];
export type Step = Refresh['step'];

export const STATE: Record<Refresh['state'], { words: string; tone: Tone }> = {
  running: { words: 'Runs now', tone: 'info' },
  waiting: { words: 'Waits', tone: 'warn' },
  candidate: { words: 'Has a candidate', tone: 'good' },
  live: { words: 'Went live', tone: 'good' },
  not_needed: { words: 'Was not needed', tone: 'quiet' },
  worse: { words: 'Gave no better version', tone: 'bad' },
  failed: { words: 'Failed', tone: 'bad' },
  cancelled: { words: 'Was stopped', tone: 'quiet' },
};

/** In the order in which they happen. */
export const STEPS: ReadonlyArray<{ step: Step; words: string }> = [
  { step: 'approval', words: 'A person allows it' },
  { step: 'passages', words: 'New passages' },
  { step: 'test_cases', words: 'Test cases from changed documents' },
  { step: 'pairs', words: 'Rows for the new passages' },
  { step: 'dataset', words: 'New dataset' },
  { step: 'training', words: 'Training' },
  { step: 'test', words: 'Test' },
  { step: 'release', words: 'Question for the release' },
];

export const stepWords = (step: Step) => STEPS.find((it) => it.step === step)?.words ?? step;

export const TRIGGER: Record<Refresh['trigger'], string> = {
  person: 'By hand',
  documents: 'Documents changed',
  test: 'A test failed',
};

export const EFFECT: Record<Schemas['DocumentEffect'], { words: string; tone: Tone }> = {
  changed: { words: 'Changed', tone: 'info' },
  gone: { words: 'Gone', tone: 'warn' },
  not_readable: { words: 'Cannot be read yet', tone: 'warn' },
};

/** What the link to the place says, where a person does their part. */
export function placeWords(path: string): string {
  if (path.endsWith('/test-cases')) return 'Decide about the test cases';
  if (path.startsWith('/registry/gates/')) return 'Open the decision';
  if (path.startsWith('/registry/versions/')) return 'Open the version';
  if (path.startsWith('/evaluation/runs/')) return 'Open the test run';
  if (path.startsWith('/evaluation')) return 'Open the test set';
  if (path.startsWith('/training/runs/')) return 'Open the training';
  if (path.startsWith('/datasets')) return 'Open the datasets';
  if (path.startsWith('/curation')) return 'Open “Curation”';
  if (path.startsWith('/serving')) return 'Open “Model servers”';
  if (path.startsWith('/cost')) return 'Open “Costs”';
  return 'Open it';
}
