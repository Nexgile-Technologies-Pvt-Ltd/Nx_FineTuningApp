/** The words and formats that the screens of the catalogue share. */
import type { paths } from '@nexgile/api-client';
import { formatNumber, NO_VALUE, PlaceLabel, StatusLabel, type Tone } from '@nexgile/ui';
import type { ReactNode } from 'react';

/** What a route answers. Taken from its path, so that another module's type of the same name
 * cannot change what these screens mean. */
type Answer<Route> = Route extends {
  responses: { 200: { content: { 'application/json': infer Body } } };
}
  ? Body
  : never;
type Body<Route> = Route extends {
  requestBody: { content: { 'application/json': infer Sent } };
}
  ? Sent
  : never;

export type ModelRow = Answer<paths['/api/v1/catalogue/models']['get']>['items'][number];
export type ModelDetails = Answer<paths['/api/v1/catalogue/models/{model_id}']['get']>;
export type Decision = ModelDetails['decisions'][number];
export type Condition = Decision['unconfirmed_conditions'][number];
export type Purpose = Decision['purpose'];
export type Licence = ModelDetails['terms'][number];
export type LicenceClass = Licence['licence_class'];
export type Approval = ModelDetails['approvals'][number];
export type NewApproval = Body<paths['/api/v1/catalogue/approvals']['post']>;
export type Rule = Answer<paths['/api/v1/catalogue/rules']['get']>[number];
export type RuleField = Rule['field'];
export type ScopeKind = Rule['scope_kind'];
export type NewRule = Body<paths['/api/v1/catalogue/rules']['post']>;
export type RuleChange = Answer<paths['/api/v1/catalogue/rules/preview']['post']>;
type Connections = Answer<paths['/api/v1/llm/connections']['get']>;
export type Connection = Connections['connections'][number];
export type ConnectionKind = Connections['kinds'][number];
export type NewConnection = Body<paths['/api/v1/llm/connections']['post']>;
export type ConnectionCheck = Answer<
  paths['/api/v1/llm/connections/{connection_id}/check']['post']
>;
export type ModelFiles = Answer<paths['/api/v1/catalogue/models/{model_id}/files']['get']>;
export type FilesState = ModelFiles['state'];
export type ModelLoad = Answer<paths['/api/v1/catalogue/loads']['get']>[number];
export type ModelAddress = Answer<paths['/api/v1/catalogue/addresses']['get']>[number];
export type Candidate = Answer<paths['/api/v1/catalogue/import/look']['post']>;
export type NewLook = Body<paths['/api/v1/catalogue/import/look']['post']>;
export type Updates = Answer<paths['/api/v1/catalogue/updates']['get']>;
export type ModelChange = Updates['changes'][number];
export type ChangeItem = ModelChange['items'][number];
export type TakenList = Answer<paths['/api/v1/catalogue/updates']['post']>;
export type RetestLine = Answer<paths['/api/v1/catalogue/retests/lines']['get']>['items'][number];
export type RetestPage = Answer<paths['/api/v1/catalogue/retests/lines/{line_id}']['get']>;
export type RetestOffer = RetestPage['offers'][number];
export type Retest = RetestPage['tests'][number];
export type RetestModel = Retest['models'][number];
export type RetestSchedule = RetestPage['schedule'];
export type RetestPlan = Answer<paths['/api/v1/catalogue/retests/lines/{line_id}/plan']['post']>;
export type Money = NonNullable<RetestPlan['cost']['high']>;
type RunsHere = ModelRow['runs_here']['result'];

export const PURPOSES: Record<Purpose, { title: string; hint: string }> = {
  base: {
    title: 'Base model',
    hint: 'Download it, tune it, distil into it or run it here.',
  },
  teacher: {
    title: 'Teacher',
    hint: 'Its answers or token scores become training data.',
  },
  judge_shaping: {
    title: 'Judge that shapes training data',
    hint: 'Its scores filter or rank training data, so the rules for teachers apply.',
  },
  judge_reporting: {
    title: 'Judge that only reports',
    hint: 'Its scores are shown and never reach training data.',
  },
};

/** The rule behind each refusal, in words. */
export const RULES: Record<Decision['code'], string> = {
  allowed: '',
  unknown_model: 'Only a model in the catalogue can be used, because its terms were checked.',
  unknown_terms: 'Unknown terms mean no.',
  blocked_by_rule: 'A rule for models comes before the terms.',
  condition_not_confirmed: 'A condition of the licence has to be confirmed first.',
  approval_needed:
    'A model whose terms limit training on its output needs a legal approval before it can shape training data.',
  approval_ended: 'An approval counts until its last day. Then the model is locked again.',
  no_weights: 'Only a model with open weights can be tuned or run here.',
};

export const FIELDS: Record<RuleField, string> = {
  model: 'Model',
  licence: 'Licence',
  publisher: 'Publisher',
  origin: 'Country of origin',
};

export const USES: Record<ModelRow['use'], string> = {
  chat: 'Chat',
  pretrained: 'Pretrained, needs tuning before it can chat',
  embedding: 'Search (embeddings)',
};

export const KINDS: Record<ModelRow['kind'], string> = {
  open_weights: 'Open weights',
  hosted: 'Runs at its provider',
  imported: 'Imported by you',
  tuned: 'Tuned here',
};

const LICENCE_TONE: Record<LicenceClass, Tone> = {
  permissive: 'good',
  conditional: 'warn',
  restricted: 'warn',
  unknown: 'bad',
};
const LICENCE_NOTE: Record<LicenceClass, string> = {
  permissive: '',
  conditional: 'has a condition',
  restricted: 'limits training on its output',
  unknown: 'unknown, so it is refused',
};

export function LicenceLabel(props: { name: string | null; kind: LicenceClass }) {
  const note = LICENCE_NOTE[props.kind];
  if (!props.name) return <StatusLabel tone="bad">Not known, so it is refused</StatusLabel>;
  return (
    <StatusLabel tone={LICENCE_TONE[props.kind]}>
      {note ? `${props.name}, ${note}` : props.name}
    </StatusLabel>
  );
}

const RUNS_HERE: Record<RunsHere, { tone: Tone; words: string }> = {
  yes: { tone: 'good', words: 'Yes' },
  perhaps: { tone: 'warn', words: 'Perhaps, it is close to the limit' },
  no: { tone: 'quiet', words: 'No' },
  unknown: { tone: 'quiet', words: 'Not known' },
};

export function RunsHereLabel(props: { result: RunsHere }) {
  const { tone, words } = RUNS_HERE[props.result];
  return <StatusLabel tone={tone}>{words}</StatusLabel>;
}

const FILES: Record<Exclude<FilesState, 'here'>, { tone: Tone; words: string }> = {
  not_here: { tone: 'quiet', words: 'Not on this computer' },
  loading: { tone: 'info', words: 'Being loaded' },
  paused: { tone: 'warn', words: 'Download paused' },
  failed: { tone: 'bad', words: 'Download stopped' },
  damaged: { tone: 'bad', words: 'Files were changed' },
};

export function FilesLabel(props: { state: FilesState }) {
  if (props.state === 'here') return <PlaceLabel local />;
  const { tone, words } = FILES[props.state];
  return <StatusLabel tone={tone}>{words}</StatusLabel>;
}

export const GAPS: Record<ModelFiles['gaps'][number], string> = {
  tokenizer: 'the tokenizer files',
  chat_template: 'the chat template',
};

/** The first part of a digest or a commit. It is enough to tell two of them apart. */
export function Digest(props: { value: string }) {
  return <code title={props.value}>{props.value.slice(0, 12)}</code>;
}

/** 29276770304 becomes "29.3 billion". */
export function formatParameters(count: number | null | undefined): string {
  if (count === null || count === undefined) return 'unknown';
  if (count >= 1e9) return `${formatNumber(count / 1e9, { maximumFractionDigits: 1 })} billion`;
  return `${formatNumber(count / 1e6, { maximumFractionDigits: 0 })} million`;
}

export function formatTokens(count: number | null | undefined): string {
  return count === null || count === undefined ? 'unknown' : `${formatNumber(count)} tokens`;
}

/** A day without a time, such as 2026-12-25. */
export function formatDay(day: string | null | undefined): string {
  if (!day) return NO_VALUE;
  const date = new Date(`${day}T00:00:00Z`);
  if (Number.isNaN(date.getTime())) return NO_VALUE;
  return new Intl.DateTimeFormat(undefined, {
    dateStyle: 'medium',
    timeZone: 'UTC',
  }).format(date);
}

let countries: Intl.DisplayNames | undefined;

/** "FR" becomes "France". */
export function countryName(code: string | null | undefined): string {
  if (!code) return 'unknown';
  countries ??= new Intl.DisplayNames(undefined, {
    type: 'region',
    fallback: 'code',
  });
  try {
    return countries.of(code) ?? code;
  } catch {
    return code;
  }
}

/** A link that opens in the browser of the computer. */
export function Source(props: { url: string; children: ReactNode }) {
  return (
    <a href={props.url} target="_blank" rel="noreferrer">
      {props.children}
    </a>
  );
}

export function NotLegalAdvice() {
  return (
    <p className="nx-hint">
      The check follows the terms as we read them on the date shown. It is not legal advice.
    </p>
  );
}
