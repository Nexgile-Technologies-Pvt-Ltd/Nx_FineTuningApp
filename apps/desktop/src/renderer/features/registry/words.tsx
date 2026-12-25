/** The words and labels that more than one registry screen shows. */
import type { Schemas } from '@nexgile/api-client';
import { Card, formatShare, StatusLabel, type Tone } from '@nexgile/ui';

export type Version = Schemas['VersionSummary'];
export type VersionDetail = Schemas['VersionDetail'];
export type VersionStatus = Schemas['VersionStatus'];
export type Score = Schemas['ScoreView'];

const STATUS: Record<VersionStatus, { words: string; tone: Tone }> = {
  candidate: { words: 'Candidate', tone: 'quiet' },
  shadow: { words: 'Shadow', tone: 'quiet' },
  canary: { words: 'Canary', tone: 'warn' },
  live: { words: 'Live', tone: 'good' },
  rollback_target: { words: 'Rollback target', tone: 'info' },
  retired: { words: 'Retired', tone: 'quiet' },
};

export const statusWords = (status: VersionStatus) => STATUS[status].words;

/** The states that a person can filter by. Shadow is not used before release 2 (RTR-12). */
export const SHOWN_STATUSES: readonly VersionStatus[] = [
  'candidate',
  'canary',
  'live',
  'rollback_target',
  'retired',
];

export function VersionState({
  version,
}: {
  version: Pick<Version, 'status' | 'traffic_percent' | 'health' | 'held' | 'is_practice'>;
}) {
  const { words, tone } = STATUS[version.status];
  const share = version.traffic_percent > 0 ? `, ${version.traffic_percent}% of traffic` : '';
  return (
    <>
      {version.health === 'damaged' && <StatusLabel tone="bad">Damaged</StatusLabel>}{' '}
      {version.health === 'deleted' && <StatusLabel tone="info">Files deleted</StatusLabel>}{' '}
      {version.held && <StatusLabel tone="bad">Held back</StatusLabel>}{' '}
      {version.is_practice && <StatusLabel tone="info">Practice, made up</StatusLabel>}{' '}
      <StatusLabel tone={tone}>
        {words}
        {share}
      </StatusLabel>
    </>
  );
}

const METHODS: Record<Version['method'], string> = {
  sft_lora: 'Fine-tuning with LoRA',
  sft_qlora: 'Fine-tuning with QLoRA',
  sft_dora: 'Fine-tuning with DoRA',
  sft_full: 'Full fine-tuning',
  dpo: 'Preference tuning (DPO)',
  kto: 'Preference tuning (KTO)',
  orpo: 'Preference tuning (ORPO)',
  grpo: 'Reinforcement tuning (GRPO)',
  continued_pretraining: 'Continued pretraining',
  distil_written: 'Distillation from written answers',
  distil_on_policy: 'On-policy distillation',
  other: 'Other',
};

export const methodWords = (method: Version['method']) => METHODS[method];

const ORIGINS: Record<Version['origin'], string> = {
  run: 'A run that finished',
  failed_run: 'The checkpoint of a run that failed, registered by hand',
  import: 'Imported from outside',
  build: 'A build of another version, with another number of bits',
};

export const originWords = (origin: Version['origin']) => ORIGINS[origin];

const AGAINST: Record<Score['against'], string> = {
  source_truth: 'Against the source documents',
  reference: 'Against the reference model',
  live: 'Against the live version',
};

export const againstWords = (against: Score['against']) => AGAINST[against];

/** A score is never shown without its interval. */
export const scoreWords = (score: Score) =>
  `${formatShare(score.value)} (${formatShare(score.low)} to ${formatShare(score.high)})`;

/** Eight characters are enough to compare two digests by eye. The whole one is in the title. */
export function Digest({ value }: { value: string }) {
  return <code title={value}>{value.slice(0, 8)}</code>;
}

export type Decision = Schemas['DecisionView'];
export type GateKind = Schemas['GateKind'];

const KINDS: Record<GateKind, string> = {
  source: 'New source',
  teacher: 'Choice of a teacher',
  dataset: 'Release of a dataset',
  promotion: 'Release of a model version',
  routing: 'Change of the routing',
  refresh: 'Automatic refresh',
};

export const GATE_KINDS = Object.keys(KINDS) as readonly GateKind[];

export const gateKindWords = (kind: GateKind) => KINDS[kind];

export function GateStateLabel({ gate }: { gate: Schemas['GateSummary'] }) {
  const { state, decision, problem_count } = gate;
  if (state === 'open') {
    return (
      <StatusLabel tone="warn">
        Waits for a decision{problem_count > 0 && ', with problems'}
      </StatusLabel>
    );
  }
  if (state === 'withdrawn') return <StatusLabel tone="quiet">Withdrawn</StatusLabel>;
  if (state === 'refused') return <StatusLabel tone="bad">Refused</StatusLabel>;
  if (!decision?.is_valid) return <StatusLabel tone="quiet">Approved, has ended</StatusLabel>;
  if (decision.is_automatic) {
    return (
      <StatusLabel tone="info">
        Not asked, {decision.by_rule ? 'by a rule' : 'gate off'}
      </StatusLabel>
    );
  }
  if (decision.override_by) {
    return <StatusLabel tone="warn">Allowed for a limited time</StatusLabel>;
  }
  return <StatusLabel tone="good">Approved</StatusLabel>;
}

/** The terms that travel with a model. Whoever passes the files on has to pass them on too. */
export function Licences({ licences }: { licences: readonly Schemas['ListedLicence'][] }) {
  return (
    <Card title="Licences that travel with it">
      {licences.length === 0 ? (
        <p>The catalogue does not know the terms of the base model. Look them up before use.</p>
      ) : (
        <ul>
          {licences.map((it) => (
            <li key={it.applies_to}>
              {it.applies_to}:{' '}
              <a href={it.url} target="_blank" rel="noreferrer">
                {it.name} {it.version}
              </a>
              . {it.summary}
            </li>
          ))}
        </ul>
      )}
    </Card>
  );
}
