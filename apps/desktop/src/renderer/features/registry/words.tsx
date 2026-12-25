/** The words and labels that more than one registry screen shows. */
import type { Schemas } from '@nexgile/api-client';
import { formatShare, StatusLabel, type Tone } from '@nexgile/ui';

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
  version: Pick<Version, 'status' | 'traffic_percent' | 'health'>;
}) {
  const { words, tone } = STATUS[version.status];
  const share = version.traffic_percent > 0 ? `, ${version.traffic_percent}% of traffic` : '';
  return (
    <>
      {version.health === 'damaged' && <StatusLabel tone="bad">Damaged</StatusLabel>}{' '}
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
