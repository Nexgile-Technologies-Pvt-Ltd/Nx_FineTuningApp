/** What each step of the guide does, and what the user decides there (WS-6). */
import type { Schemas } from '@nexgile/api-client';
import type { IconName, Tone } from '@nexgile/ui';

export type Guide = Schemas['GuideView'];
export type Step = Schemas['GuideStepView'];
export type StepId = Step['id'];
export type Start = Guide['starts_from'];

export interface StepWords {
  /** "The app will …" */
  app: readonly string[];
  /** "You decide …" */
  you: readonly string[];
  /** Said only in the practice project. */
  practice?: string;
  /** The practice file for this step. */
  file?: { name: 'examples' | 'cases'; saveAs: string; label: string };
  open: string;
  /** Where the step is when its module does not name a screen. The first one that is there. */
  paths: readonly string[];
}

export const STEP_WORDS: Record<StepId, StepWords> = {
  task: {
    app: ['keep the data, runs, versions, tests and costs of this one task together'],
    you: [
      'which one task the model should do: something that people do often and that has a right answer',
      'who answers for the results',
    ],
    open: 'Open the model line',
    paths: ['/projects/lines/:lineId'],
  },
  fit: {
    app: [
      'compare tuning with cheaper ways, such as a better prompt or a smaller model',
      'answer “fine-tune”, “not yet” or “do not fine-tune”, with the rule and the number behind it',
    ],
    you: [
      'how the work looks: you answer six questions',
      'whether to follow a “no”. To go on in spite of it, a named person has to give a reason',
    ],
    practice:
      'Choose any answers and press “Decide”. Nobody pays for made-up work, so the answer will be “not yet” or “no”. Then press “Overrule this” and write “Practice” as the reason.',
    open: 'Open the fit check',
    paths: ['/fit'],
  },
  connect: {
    app: [
      'read the documents in the places that you allow, and only there',
      'notice when a document changes later',
    ],
    you: ['which places it may read', 'who has allowed that'],
    open: 'Open the sources',
    paths: ['/sources'],
  },
  curate: {
    app: ['look for copies, personal data and pages that it could not read'],
    you: ['what happens to a doubtful document', 'which personal data is made unreadable'],
    open: 'Open the curation',
    paths: ['/curation'],
  },
  build_dataset: {
    app: [
      'write questions and answers from your documents, or import yours',
      'keep some rows apart for tests, and look for rows that are in both parts',
    ],
    you: [
      'whether the rows are right: read a sample, and leave out what is wrong',
      'when the version is frozen. After that nobody can change it',
    ],
    practice:
      'Save the practice file. Then create a dataset, and import the file under “Import and export”. Press “Split rows”, and then “Freeze version”.',
    file: {
      name: 'examples',
      saveAs: 'sample-claims.jsonl',
      label: 'Save the practice file',
    },
    open: 'Open the datasets',
    paths: ['/datasets'],
  },
  train: {
    app: [
      'work out memory, time and cost before anything starts',
      'train on this computer or on your GPU server, and show how it goes',
    ],
    you: [
      'whether a model may learn from this dataset. The app asks on the page “Decisions”',
      'which base models to try, and whether to start, now that you know the cost',
    ],
    practice:
      'Press “New training”. The app asks for a decision about the dataset: approve it on the page “Decisions”. Then press “New training” again, choose a small model, and press “Show the plan”.',
    open: 'Open the training',
    paths: ['/training'],
  },
  evaluate: {
    app: [
      'ask the new version the same test questions as before, and grade the answers',
      'show each answer that is wrong',
    ],
    you: [
      'which questions are in the test, and what counts as right',
      'when a version is good enough',
    ],
    practice:
      'Save the practice test. Then create a test set from the file, and start a run. A practice version does not have to pass every rule for a release. When you have looked at its result, you can skip this step.',
    file: { name: 'cases', saveAs: 'sample-cases.csv', label: 'Save the practice test' },
    open: 'Open the tests',
    paths: ['/evaluation'],
  },
  approve: {
    app: [
      'put the data, the settings and the test results of a version on one page',
      'check the release rules',
    ],
    you: ['whether this version may answer real questions, and why'],
    practice:
      'Open the version, and see what stands there for the person who decides. A practice version needs no release, so you can skip this step.',
    open: 'Open the versions',
    paths: ['/registry'],
  },
  serve: {
    app: [
      'start the version and give you an address for your programs',
      'keep the version before it, so that you can go back',
    ],
    you: ['how many of the questions go to the new version', 'when to go back'],
    practice: 'A practice version is not for real questions, so you can skip this step.',
    open: 'Open the model servers',
    paths: ['/serving'],
  },
  monitor: {
    app: ['test the live version again and again, and warn you when it gets worse'],
    you: ['how often it checks', 'what happens after a warning: train again, or go back'],
    practice:
      'Nothing answers real questions in the practice project, so there is nothing to check. Skip this step, and you have seen the whole way.',
    open: 'Open the live checks',
    paths: ['/monitoring/lines/:lineId', '/monitoring'],
  },
};

/** The routes of the paths above, for `useFirstOpenPath`. */
export const routeOf = (path: string): string =>
  path === '/projects/lines/:lineId'
    ? '/projects/lines/:id'
    : path === '/monitoring/lines/:lineId'
      ? '/monitoring/lines/:id'
      : path;

export const STEP_STATES: Record<Step['state'], { tone: Tone; icon: IconName; words: string }> = {
  to_do: { tone: 'quiet', icon: 'stateNone', words: 'To do' },
  running: { tone: 'info', icon: 'stateRunning', words: 'Running' },
  needs_attention: { tone: 'warn', icon: 'stateWarn', words: 'Needs attention' },
  failed: { tone: 'bad', icon: 'stateBad', words: 'Failed' },
  done: { tone: 'good', icon: 'stateGood', words: 'Done' },
  do_again: { tone: 'warn', icon: 'stateStale', words: 'Do it again' },
  not_needed: { tone: 'quiet', icon: 'stateOff', words: 'Not needed' },
  not_here: { tone: 'quiet', icon: 'stateOff', words: 'Not in this version' },
  stopped: { tone: 'bad', icon: 'stateBad', words: 'The guide stops here' },
  later: { tone: 'quiet', icon: 'stateWaiting', words: 'Later' },
};

export const STARTS: ReadonlyArray<{ value: Start; label: string; hint: string }> = [
  {
    value: 'documents',
    label: 'Documents',
    hint: 'Such as manuals, policies or tickets. The app writes questions and answers from them.',
  },
  {
    value: 'examples',
    label: 'Questions with right answers',
    hint: 'In a file, or in a dataset of this model line. You need no documents then.',
  },
];

export const guidePath = (line: { line_id: string; project_id: string }): string =>
  `/projects/lines/${encodeURIComponent(line.line_id)}/guide?project=${encodeURIComponent(line.project_id)}`;
