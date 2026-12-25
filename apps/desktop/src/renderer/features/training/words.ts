/** The words for the states, phases and events of a run. */
import {
  formatBytes,
  formatMemory,
  formatDuration,
  formatMoney,
  formatNumber,
  formatShare,
  NO_VALUE,
  plural,
} from '@nexgile/ui';
import { big, type CandidatePlan, type Event, type StepEvent } from './data';

export const PHASE: Record<Extract<Event, { type: 'phase' }>['phase'], string> = {
  checking: 'Checking the files',
  loading_model: 'Loading the model',
  reading_rows: 'Reading the rows',
  training: 'Training',
  saving: 'Saving the result',
};

export const METHOD: Record<string, string> = {
  sft: 'Learn from answers (SFT)',
  dpo: 'Learn from preferences (DPO)',
  kto: 'Learn from good and bad answers (KTO)',
  orpo: 'Learn answers and preferences together (ORPO)',
  continued_pretraining: 'Continue the pretraining',
  grpo: 'Learn from a grader (reinforcement, GRPO)',
  distil_on_policy: 'Learn from a teacher while answering',
};

const share = (value: number | null | undefined) =>
  value === null || value === undefined ? 'no grade' : formatShare(value);

/** As the engine names it: LoRA, QLoRA, DoRA, QDoRA or Full tuning. */
export function tuningName(tuning: string, bits: number): string {
  if (tuning === 'none') return 'Full tuning';
  return `${bits === 16 ? '' : 'Q'}${tuning === 'dora' ? 'DoRA' : 'LoRA'}`;
}

const loss = (value: number | null) =>
  value === null ? 'not a number' : formatNumber(value, { maximumFractionDigits: 4 });

const WHY_SAVED: Record<Extract<Event, { type: 'checkpoint' }>['reason'], string> = {
  schedule: 'as planned',
  best: 'because it is the best one so far',
  pause: 'before the pause',
  cancel: 'before the end, because you cancelled',
  end: 'at the end',
};

/** One event as a sentence. */
export function sentence(event: Event): string {
  switch (event.type) {
    case 'start': {
      const place = event.devices.map((device) => device.name).join(', ') || 'this computer';
      const again =
        event.resumed_from_step === null || event.resumed_from_step === undefined
          ? 'Started'
          : `Went on from step ${formatNumber(event.resumed_from_step)}`;
      return `${again} on ${place}, with weights in ${event.weights_bits} bits.`;
    }
    case 'phase':
      return `${PHASE[event.phase]}.`;
    case 'rows':
      return [
        `${plural(event.train_rows, 'row', 'rows')} to train on, and ${formatNumber(event.validation_rows)} to check with.`,
        `${formatNumber(event.cut_rows)} cut because they are too long.`,
        `${formatNumber(event.dropped_rows)} left out because nothing to learn is left in them.`,
      ].join(' ');
    case 'step':
      return `Step ${formatNumber(event.step)}: loss ${loss(event.loss)}.`;
    case 'validation':
      return `Checked at step ${formatNumber(event.step)}: loss ${loss(event.loss)}${event.best ? ', the lowest so far' : ''}.`;
    case 'memory':
      return `${formatMemory(event.total_bytes)} of memory in use at step ${formatNumber(event.step)}.`;
    case 'checkpoint':
      return `Checkpoint of step ${formatNumber(event.step)} saved ${WHY_SAVED[event.reason]}.`;
    case 'warning':
      return [event.message, event.next_step].filter(Boolean).join(' ');
    case 'reward':
      return `Step ${formatNumber(event.step)}: ${share(event.reward)} of the answers passed the graders, ${formatNumber(Math.round(event.answer_tokens))} tokens long on average.`;
    case 'grader_check':
      return `Checked at step ${formatNumber(event.step)}: ${share(event.test_score)} of the validation questions got an answer that passed.${event.falls > 0 ? ` The reward rose while this fell ${plural(event.falls, 'time', 'times')} in a row.` : ''}`;
    case 'stage_end':
      return event.message;
    case 'end':
      return [event.message, event.next_step].filter(Boolean).join(' ');
  }
}

/** What has to be downloaded before a candidate can start. */
export function downloadWords(candidate: CandidatePlan): string {
  const size = big(candidate.download_bytes);
  const time = candidate.download_seconds;
  return [
    size === null ? 'the size is not known' : formatBytes(size),
    time === null ? 'the time is not known yet' : `about ${formatDuration(time)}`,
  ].join(', ');
}

/** "76%, 14.2 GB" for each GPU. The system does not always say it. */
export function gpuUse(gpus: StepEvent['gpus']): string {
  if (gpus.length === 0) return 'not available';
  return gpus
    .map((gpu) => {
      const use =
        gpu.use_percent == null ? 'use not available' : `${formatNumber(gpu.use_percent)}%`;
      const memory =
        gpu.memory_used_bytes == null
          ? 'memory not available'
          : formatMemory(gpu.memory_used_bytes);
      return gpus.length > 1 ? `GPU ${gpu.index + 1}: ${use}, ${memory}` : `${use}, ${memory}`;
    })
    .join('. ');
}

/** "30 min to 1 h". */
export function timeRange(low: number | null | undefined, high: number | null | undefined): string {
  if (low == null || high == null) return 'not known yet';
  if (low === high) return formatDuration(high);
  return `${formatDuration(low)} to ${formatDuration(high)}`;
}

export function costRange(
  low: string | null | undefined,
  high: string | null | undefined,
  currency: string | null | undefined,
): string {
  if (low == null || high == null || currency == null) return NO_VALUE;
  const money = (micros: string) => formatMoney(Number(micros), currency);
  return low === high ? money(high) : `${money(low)} to ${money(high)}`;
}

/** The size of the weights, and what the smaller format saves. */
export function weightsWords(choice: {
  bits: number;
  method_name: string;
  weights_bytes: string | null;
  saved_bytes: string | null;
}): string {
  const size = big(choice.weights_bytes);
  const saved = big(choice.saved_bytes);
  return [
    `${choice.bits} bits (${choice.method_name})`,
    size === null ? 'size not known' : formatBytes(size),
    ...(saved ? [`saves ${formatBytes(saved)}`] : []),
  ].join(', ');
}

const FIELDS: Record<string, string> = {
  weights_bits: 'Bits of the weights',
  compute: 'Number format of the calculation',
  rank: 'Rank',
  alpha: 'Alpha',
  target_modules: 'Trained layers',
  batch_size: 'Batch size',
  gradient_accumulation: 'Batches per step',
  max_length: 'Longest row',
  seed: 'Seed',
  every_steps: 'Steps between two of them',
  every_minutes: 'Minutes between two of them',
  min_change: 'Smallest improvement that counts',
  keep: 'Checkpoints to keep',
  epochs: 'Epochs',
  max_steps: 'Most steps',
  learning_rate: 'Learning rate',
  scheduler: 'Course of the learning rate',
  warmup_ratio: 'Warm-up',
  weight_decay: 'Weight decay',
  max_grad_norm: 'Limit of the gradients',
  gradient_checkpointing: 'Save memory',
  beta: 'Beta',
  dropout: 'Dropout',
  early_stopping: 'Stop early',
  patience: 'Checks without a lower loss',
};
const SHARES: ReadonlySet<string> = new Set(['warmup_ratio', 'dropout']);

/** Shares are entered and shown in per cent. */
export const isShare = (field: string) => SHARES.has(lastPart(field));

const lastPart = (field: string) => field.split('.').at(-1) ?? field;

/** `stages[0].settings.learning_rate` as people say it. A field without words keeps its name. */
export function fieldName(field: string): string {
  const name = FIELDS[lastPart(field)] ?? field;
  const stage = /^stages\[(\d+)\]/.exec(field)?.[1];
  return stage && stage !== '0' ? `${name} in part ${Number(stage) + 1}` : name;
}

export function settingValue(field: string, value: unknown): string {
  if (value === null || value === undefined) return 'nothing';
  if (typeof value === 'boolean') return value ? 'on' : 'off';
  if (typeof value !== 'number') return String(value);
  if (isShare(field)) return `${formatNumber(value * 100)}%`;
  if (value !== 0 && Math.abs(value) < 0.001) return value.toExponential();
  return formatNumber(value, Math.abs(value) < 0.1 ? { maximumSignificantDigits: 3 } : {});
}
