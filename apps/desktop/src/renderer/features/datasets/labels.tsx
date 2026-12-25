/** The words for every state. One place, so that a state has the same name on each screen. */
import { plural, StatusLabel } from '@nexgile/ui';
import type {
  Decision,
  ExportFormat,
  FilePreview,
  Message,
  Mistake,
  QuestionKind,
  Row,
  Run,
  Side,
  Version,
} from './api';

export const SIDE: Record<Side, string> = {
  train: 'Training',
  validation: 'Validation',
  test: 'Test',
};

export const SIDES: readonly Side[] = ['train', 'validation', 'test'];

export const CHECK: Record<Row['check'], string> = {
  not_checked: 'Not checked',
  passed: 'Supported',
  failed: 'Not supported',
  review: 'Needs a person',
  unsure: 'Unsure',
};

export const REVIEW: Record<Row['review'], string> = {
  unreviewed: 'Not reviewed',
  accepted: 'Accepted',
  edited: 'Edited',
  rejected: 'Rejected',
};

export const LEFT_OUT: Record<NonNullable<Row['left_out']>, { state: string; title: string }> = {
  by_user: { state: 'Left out', title: 'This row is left out' },
  not_supported: {
    state: 'Not supported',
    title: 'This row was rejected, because no passage supports it',
  },
  rejected: { state: 'Rejected', title: 'A reviewer rejected this row' },
  not_better: {
    state: 'Not better',
    title: 'This pair was rejected, because its better answer is not better',
  },
  prompt_limit: { state: 'Over the limit', title: 'The same question has enough pairs already' },
  answered: {
    state: 'Answered',
    title: 'This row was rejected, because a document answers the question',
  },
  copy: { state: 'Copy', title: 'Another row asks and answers the same' },
  contradicts: {
    state: 'Contradicts',
    title: 'A person decided that another answer to this question is right',
  },
  for_testing: {
    state: 'For testing',
    title: 'This row asks nearly the same as a conversation of an agent that is for testing',
  },
};

export const MISTAKE: Record<Mistake, string> = {
  missing_step: 'A step or a condition is missing',
  wrong_fact: 'A fact is wrong, such as an amount or a name',
  wrong_rule: 'A rule is applied in the wrong way',
};

/** Who wrote something, inside a sentence. */
export const WRITER: Record<Row['origin'], string> = {
  person: 'a person',
  import: 'an imported file',
  teacher: 'a model',
};

export const FLAG: Record<NonNullable<Row['flag']>, string> = {
  available: 'Document is there',
  changed: 'Document has changed',
  excluded: 'Document was excluded',
  deleted: 'Document was deleted',
  missing: 'Passage is gone',
};

export const DECISION: Record<Decision, string> = {
  accept: 'Accepted',
  edit: 'Edited',
  reject: 'Rejected',
};

/** What a button or a run did, for example “3 rows were added.” */
export const added = (count: number) => `${plural(count, 'row was', 'rows were')} added.`;

/** Where a passage stands in its document. It can go over to another page. */
export function pagesOf(passage: { page: number | null; last_page: number | null }): string | null {
  const { page, last_page: last } = passage;
  if (page === null) return null;
  return last === null || last <= page ? `page ${page}` : `pages ${page} to ${last}`;
}

export function versionName(version: Pick<Version, 'dataset_name' | 'number'>): string {
  return `“${version.dataset_name}” version ${version.number}`;
}

export function VersionState({ state }: { state: Version['state'] }) {
  return state === 'frozen' ? (
    <StatusLabel tone="good">Frozen</StatusLabel>
  ) : (
    <StatusLabel tone="info">Draft</StatusLabel>
  );
}

export function CheckLabel({ check }: { check: Row['check'] }) {
  const words = CHECK[check];
  switch (check) {
    case 'passed':
      return <StatusLabel tone="good">{words}</StatusLabel>;
    case 'failed':
      return <StatusLabel tone="bad">{words}</StatusLabel>;
    case 'not_checked':
      return <StatusLabel tone="quiet">{words}</StatusLabel>;
    default:
      return <StatusLabel tone="warn">{words}</StatusLabel>;
  }
}

export function ReviewLabel({ review }: { review: Row['review'] }) {
  const words = REVIEW[review];
  switch (review) {
    case 'accepted':
    case 'edited':
      return <StatusLabel tone="good">{words}</StatusLabel>;
    case 'rejected':
      return <StatusLabel tone="bad">{words}</StatusLabel>;
    default:
      return (
        <StatusLabel tone="quiet" icon="stateWaiting">
          {words}
        </StatusLabel>
      );
  }
}

export const BLIND = 'Hidden: this row is a blind test case';

const ROLE: Record<string, string> = {
  system: 'Instruction',
  developer: 'Instruction',
  user: 'Question',
  assistant: 'Answer',
  tool: 'Tool result',
};

/** The name of a role. `which` says which answer it is, for example "Better". */
export function roleName(role: string, which = ''): string {
  const name = ROLE[role] ?? role;
  return which ? `${which} ${name.toLowerCase()}` : name;
}

/** A message as text. A call of a tool has no text of its own. */
export function messageText(message: Message): string {
  const calls = (message.tool_calls ?? []).map((call) => `${call.name}(${call.arguments})`);
  return [message.content, ...calls].filter(Boolean).join('\n');
}

function last(messages: readonly Message[], role: string): string {
  const found = messages.findLast((message) => message.role === role);
  return found ? messageText(found) : '';
}

export function question(row: Row): string {
  return row.hidden ? BLIND : last(row.messages, 'user');
}

export function answer(row: Row): string {
  if (row.hidden) return '';
  return last(row.kind === 'preference' ? row.chosen : row.messages, 'assistant');
}

export function origin(row: Row): string {
  if (row.origin === 'person') return row.written_by ?? 'A person';
  if (row.origin === 'import') return 'Imported file';
  return row.teacher ?? 'A model';
}

/** Everything a row says, for a comparison line by line. */
export function wholeText(row: Row): string {
  if (row.hidden) return BLIND;
  const parts = (messages: readonly Message[], which = '') =>
    messages.map((message) => `${roleName(message.role, which)}:\n${messageText(message)}`);
  return [
    ...parts(row.messages),
    ...parts(row.chosen, 'Better'),
    ...parts(row.rejected, 'Worse'),
    ...(row.preference
      ? [`Why the better answer is better: ${row.preference.reason ?? 'not said'}`]
      : []),
    ...(row.preference?.harmful ? ['The worse answer has harmful content.'] : []),
    `Category: ${row.category ?? 'none'}`,
    `Side: ${SIDE[row.split]}`,
  ].join('\n\n');
}

export const QUESTION_KINDS: Record<QuestionKind, string> = {
  fact: 'One fact, such as an amount or a deadline',
  procedure: 'How something is done, step by step',
  condition: 'When a rule applies, and its exceptions',
  reason: 'Why a rule exists',
  comparison: 'How two things differ',
  case: 'A short case from daily work',
};

export const RUN_KIND: Record<Run['kind'], string> = {
  pairs: 'Questions and answers from passages',
  support: 'Check of the answers',
  worse_answers: 'Worse answers for good ones',
  made_up: 'Made-up rows for thin categories',
  unanswered: 'Questions without an answer in the documents',
  refusals: 'Messages to refuse',
  compare: 'Comparison of answers',
};

/** What the steps and the results of a run are called. Without `empty`, a run has no such steps. */
export const RUN_RESULT: Record<
  Run['kind'],
  { step: string; steps: string; made: string; empty?: string }
> = {
  pairs: {
    step: 'passage',
    steps: 'passages',
    made: 'Rows made',
    empty: 'Passages with too little for a question',
  },
  support: { step: 'row', steps: 'rows', made: 'Rows that passed' },
  worse_answers: {
    step: 'answer',
    steps: 'answers',
    made: 'Pairs made',
    empty: 'Answers that no such mistake fits',
  },
  made_up: {
    step: 'request',
    steps: 'requests',
    made: 'Rows made up',
    empty: 'Requests that gave no new question',
  },
  unanswered: {
    step: 'request',
    steps: 'requests',
    made: 'Questions made',
    empty: 'Requests that gave no new question',
  },
  refusals: {
    step: 'request',
    steps: 'requests',
    made: 'Messages made',
    empty: 'Requests that gave no new message',
  },
  compare: {
    step: 'pair',
    steps: 'pairs',
    made: 'Contradictions found',
    empty: 'Pairs without a contradiction',
  },
};

/** What the model learns from a row, after “Teaches the model to”. */
export const PURPOSE: Record<Row['purpose'], string> = {
  answer: 'answer from the documents',
  not_in_documents: 'say that the documents have no answer',
  refusal: 'refuse',
  question: 'answer by itself, while a teacher scores each word',
};

/** The formats that a record of a file can have. */
export const SHAPE: Record<keyof FilePreview['shapes'] & string, string> = {
  rows: 'Rows of this app',
  chat: 'Chat (OpenAI)',
  preference: 'Better and worse answer',
  sharegpt: 'ShareGPT',
  alpaca: 'Alpaca',
  prompt: 'Prompt and completion',
  table: 'Table of questions and answers',
  text: 'Plain text, without questions',
  columns: 'Table with your columns',
};

export const FORMATS: Record<ExportFormat, string> = {
  chat: 'Chat, as OpenAI and most trainers read it (JSONL)',
  preference: 'Better and worse answers (JSONL)',
  alpaca: 'Alpaca (JSONL)',
  sharegpt: 'ShareGPT (JSONL)',
  csv: 'Table for a spreadsheet (CSV)',
  rows: 'Everything the app knows (JSONL)',
  parquet: 'Everything the app knows (Parquet)',
};

export const ROLE_NAMES = [
  { value: 'user', label: 'The person who asks' },
  { value: 'assistant', label: 'The model that answers' },
  { value: 'system', label: 'The instruction for the model' },
  { value: 'tool', label: 'The result of a tool' },
] as const;
