/** Words and small sums that both parts of the screen use. */
import type { Schemas } from '@nexgile/api-client';
import { formatDuration, formatNumber, type Tone } from '@nexgile/ui';

export type Report = Schemas['ProbeReport'];
export type Verdict = Schemas['Verdict'];
export type Gpu = Schemas['Gpu'];
export type Pack = Schemas['PackStatus'];
export type PackKind = Pack['kind'];
export type Comparison = Schemas['RunComparison'];
export type GpuServer = Schemas['GpuServer'];
export type ServerFile = Schemas['ServerFile'];
export type ClusterOverview = Schemas['ClusterOverview'];
export type ClusterRun = Schemas['ClusterRun'];
export type ClusterUnitShare = Schemas['ClusterUnitShare'];
export type RunPriority = Schemas['RunPriority'];

const GIB = 1024 ** 3;

/** Memory is sold in powers of 1,024: a 24 GB card has 24 × 1,024³ bytes. */
export function formatMemory(bytes: number | null | undefined): string {
  if (bytes === null || bytes === undefined) return 'unknown';
  return `${formatNumber(bytes / GIB, { maximumFractionDigits: 1 })} GB`;
}

/** Free and total are both shown, because free is what counts. */
export function freeOf(
  free: number | null | undefined,
  total: number | null | undefined,
  format: (bytes: number | null | undefined) => string = formatMemory,
): string {
  if (free == null && total == null) return 'unknown';
  return `${free == null ? 'unknown' : format(free)} free of ${total == null ? 'unknown' : format(total)}`;
}

export const METHODS: Record<Verdict['method'], { name: string; note: string }> = {
  chat: { name: 'Chat', note: 'Talk to a model to test it' },
  lora: { name: 'Train with LoRA', note: 'Weights in 16 bits' },
  qlora_8bit: { name: 'Train with QLoRA, 8 bits', note: 'About half the memory' },
  qlora_4bit: { name: 'Train with QLoRA, 4 bits', note: 'The least memory' },
  dpo: { name: 'Preference tuning (DPO)', note: 'With weights in 4 bits' },
};

/** How a run learned: `lora`, `qlora_4bit`, `dpo`, or another method of the run file. A run that
 * trained no usual adapter has `+dora` or `+full` behind it. */
export function howItLearned(method: string): string {
  const [learns = '', trains] = method.split('+');
  const usual = learns.replace(/^q?lora.*$/, '');
  const what = trains === 'full' ? 'all weights' : trains === 'dora' ? 'DoRA' : 'LoRA';
  if (usual === 'distil_on_policy') return `a teacher that scores answers, with ${what}`;
  return usual ? `${usual.toUpperCase()} with ${what}` : what;
}

export const ABILITIES: Record<Verdict['ability'], { tone: Tone; word: string; short: string }> = {
  runs: { tone: 'good', word: 'Runs', short: 'Runs' },
  runs_slowly: { tone: 'warn', word: 'Runs slowly', short: 'Slowly' },
  does_not_run: { tone: 'bad', word: 'Does not run', short: 'No' },
  unknown: { tone: 'quiet', word: 'Unknown', short: 'Unknown' },
};

export const SERVER_STATES: Record<GpuServer['state'], { tone: Tone; word: string }> = {
  not_checked: { tone: 'quiet', word: 'Not checked yet' },
  confirm_key: { tone: 'warn', word: 'Key to confirm' },
  key_changed: { tone: 'bad', word: 'Refused: other key' },
  key_password: { tone: 'warn', word: 'Password needed' },
  unreachable: { tone: 'bad', word: 'Not reached' },
  unfit: { tone: 'bad', word: 'Cannot train' },
  no_software: { tone: 'warn', word: 'Software missing' },
  ready: { tone: 'good', word: 'Ready' },
};

export const PRIORITIES: Record<RunPriority, { name: string; note: string }> = {
  low: { name: 'Low', note: 'After all other runs of its unit.' },
  normal: { name: 'Normal', note: 'In the order in which the runs came.' },
  urgent: {
    name: 'Urgent',
    note: 'Before all others. When its unit has no GPU left, it interrupts another run of the unit, which goes on later from its last checkpoint.',
  },
};

/** “Starts in about 2 hours”. The estimate is rough, so nobody should read seconds from it. */
export function expectedIn(
  verb: 'Starts' | 'Ends',
  time: string | null,
  now: number = Date.now(),
): string {
  if (!time) return 'Not known yet';
  const seconds = (Date.parse(time) - now) / 1000;
  if (seconds < 90) return `${verb} soon`;
  return `${verb} in about ${formatDuration(Math.round(seconds / 60) * 60)}`;
}

/** “2 × NVIDIA A100, 80 GB”, or why there is nothing to say. */
export function gpusOf(server: GpuServer): string {
  if (!server.check) return 'not known before the first check';
  const names = new Map<string, number>();
  for (const gpu of server.check.machine.gpus) {
    const name = `${gpu.name}, ${formatMemory(gpu.memory_total_bytes)}`;
    names.set(name, (names.get(name) ?? 0) + 1);
  }
  if (names.size === 0) return 'none found';
  return [...names].map(([name, count]) => (count > 1 ? `${count} × ${name}` : name)).join('; ');
}

export const SYSTEMS: Record<Report['machine']['os'], string> = {
  windows: 'Windows',
  macos: 'macOS',
  linux: 'Linux',
  other: 'Other system',
};

const works = (verdict: Verdict) => verdict.ability === 'runs' || verdict.ability === 'runs_slowly';

function largest(verdicts: readonly Verdict[], fits: (verdict: Verdict) => boolean) {
  return verdicts
    .filter((verdict) => works(verdict) && fits(verdict))
    .sort((a, b) => b.parameters - a.parameters)[0];
}

export interface Summary {
  tone: Tone;
  title: string;
  text: string;
}

/** The answer in two sentences, for the top of the screen. */
export function summarise(report: Report): Summary {
  const training = largest(report.verdicts, (verdict) => verdict.method !== 'chat');
  const chat = largest(report.verdicts, (verdict) => verdict.method === 'chat');
  const chatText = chat
    ? `You can chat with models up to ${chat.model_size} here.`
    : 'It has too little memory to chat with a model.';
  if (training) {
    return {
      tone: 'good',
      title: `This computer can train models up to ${training.model_size}.`,
      text: `${METHODS[training.method].name} makes the largest size possible. ${chatText}`,
    };
  }
  if (report.verdicts.some((verdict) => verdict.ability === 'unknown')) {
    return {
      tone: 'warn',
      title: 'The app could not find out what this computer can train.',
      text: `${chatText} The table below says which value is missing.`,
    };
  }
  const gpu = report.machine.gpus.find((item) => item.id === report.chosen_gpu_id);
  return {
    tone: 'info',
    title: 'Training needs another computer.',
    text: `${gpu?.problem ?? 'This computer has no GPU that can train.'} Everything else works here: prepare data, start training on a GPU server, and look at results. ${chatText}`,
  };
}

/** An error of 0.1 is an estimate that was 10 % above the measurement. */
export function errorInWords(error: number | null): string {
  if (error === null) return 'not measured';
  const percent = Math.round(Math.abs(error) * 100);
  if (percent === 0) return 'less than 1 %';
  return `${formatNumber(percent)} % too ${error > 0 ? 'high' : 'low'}`;
}

export function timeRange(low: number | null, high: number | null): string {
  if (low === null || high === null) return 'unknown';
  return `${formatDuration(low)} to ${formatDuration(high)}`;
}
