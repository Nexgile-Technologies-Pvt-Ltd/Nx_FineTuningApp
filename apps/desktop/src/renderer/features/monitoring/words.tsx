/** The words and labels that more than one screen of `monitoring` shows. */
import type { Schemas } from '@nexgile/api-client';
import { formatNumber, formatShare, StatusLabel, type Tone } from '@nexgile/ui';

export type Watch = Schemas['LineWatch'];
export type Schedule = Schemas['WatchSchedule'];
export type LiveCheck = Schemas['LiveCheck'];
export type Part = Schemas['PartResult'];
export type Alert = Schemas['WatchAlert'];

/** The events that change what these screens show. */
export const TOPICS = ['monitoring', 'registry.version'];

const WATCH: Record<Watch['state'], { words: string; tone: Tone }> = {
  needs_attention: { words: 'Needs attention', tone: 'bad' },
  overdue: { words: 'Checks have stopped', tone: 'bad' },
  off: { words: 'Checks are off', tone: 'warn' },
  not_checked_yet: { words: 'Not checked yet', tone: 'warn' },
  fine: { words: 'Fine', tone: 'good' },
  no_live_version: { words: 'No live version', tone: 'quiet' },
};

export function WatchLabel({ state }: { state: Watch['state'] }) {
  return <StatusLabel tone={WATCH[state].tone}>{WATCH[state].words}</StatusLabel>;
}

export const watchTone = (state: Watch['state']) => WATCH[state].tone;

/** What needs a person comes first. */
export const byUrgency = (a: Watch, b: Watch) => {
  const order = Object.keys(WATCH);
  return order.indexOf(a.state) - order.indexOf(b.state) || a.line_name.localeCompare(b.line_name);
};

const CHECK: Record<LiveCheck['state'], { words: string; tone: Tone; icon?: 'stateWaiting' }> = {
  waiting: { words: 'Waits for its turn', tone: 'quiet', icon: 'stateWaiting' },
  running: { words: 'Runs now', tone: 'info' },
  fine: { words: 'Fine', tone: 'good' },
  worse: { words: 'Got worse', tone: 'bad' },
  not_run: { words: 'Did not run', tone: 'bad' },
  skipped: { words: 'Skipped', tone: 'quiet' },
};

export function CheckLabel({ check }: { check: LiveCheck }) {
  const { words, tone, icon } = CHECK[check.state];
  return (
    <StatusLabel tone={tone} {...(icon ? { icon } : {})}>
      {words}
      {check.is_late && ', late'}
    </StatusLabel>
  );
}

const DAYS = ['Monday', 'Tuesday', 'Wednesday', 'Thursday', 'Friday', 'Saturday', 'Sunday'];

export const dayOptions = DAYS.map((label, index) => ({ value: String(index), label }));

export function scheduleWords(schedule: Schedule): string {
  if (!schedule.is_on) return 'Off';
  if (schedule.every === 'hour') return 'Every hour';
  if (schedule.every === 'six_hours') return 'Every six hours';
  if (schedule.every === 'day') return `Every day at ${schedule.at}`;
  return `Every ${DAYS[schedule.weekday ?? 0]} at ${schedule.at}`;
}

const START: Record<Schemas['StartKind'], string> = {
  release: 'The test at release',
  first_check: 'The first check',
  new_test_set: 'The first check after the test set changed',
};

export const startWords = (kind: Schemas['StartKind']) => START[kind];

export const partName = (part: Part) => part.name ?? 'All cases';

/** A share is never shown without its interval, when there is one. */
export function resultWords(part: Part): string {
  const share = formatShare(part.rate);
  if (part.low == null || part.high == null) return share;
  return `${share} (${formatShare(part.low)} to ${formatShare(part.high)})`;
}

/** The difference of two shares, with its sign: "−4.0". */
export function signed(change: number): string {
  const value = formatNumber(Math.abs(change * 100), {
    minimumFractionDigits: 1,
    maximumFractionDigits: 1,
  });
  if (Math.abs(change) < 0.0005) return value;
  return `${change < 0 ? '−' : '+'}${value}`;
}

export const points = (change: number) => `${signed(change)} points`;

const TREND: Record<Schemas['Trend'], { words: string; tone: Tone }> = {
  better: { words: 'Clearly better', tone: 'good' },
  no_clear_change: { words: 'No clear change', tone: 'quiet' },
  worse: { words: 'Clearly worse', tone: 'bad' },
};

export function TrendLabel({ trend }: { trend: Schemas['Trend'] | null | undefined }) {
  if (!trend) return <>Nothing to compare with</>;
  return <StatusLabel tone={TREND[trend].tone}>{TREND[trend].words}</StatusLabel>;
}

const ALERT: Record<Alert['kind'], string> = {
  worse: 'The model got worse',
  not_run: 'A check did not run',
  may_not_serve: 'A live version may not answer users',
  broken_links: 'The trace has holes',
  inputs_changed: 'People ask something else',
  inputs_not_read: 'Live requests could not be read',
  quality_fell: 'The live answers got worse',
  quality_not_scored: 'Live answers were not scored',
  stepped_back: 'A live version failed',
  failures_not_seen: 'Nobody can see failures',
  refresh_failed: 'A refresh gave no better version',
  removal_waits: 'A removal waits for somebody',
};

const ABOUT_TRAFFIC: ReadonlyArray<Alert['kind']> = [
  'inputs_changed',
  'inputs_not_read',
  'quality_fell',
  'quality_not_scored',
];

export const isAboutTraffic = (alert: Alert) => ABOUT_TRAFFIC.includes(alert.kind);

export const alertKindWords = (kind: Alert['kind']) => ALERT[kind];

/** Where a person looks into an alert. */
export function alertPath(alert: Alert): string {
  if (alert.kind === 'may_not_serve' && alert.version_id) {
    return `/registry/versions/${alert.version_id}`;
  }
  if (alert.kind === 'broken_links') return '/registry/trace';
  if (alert.removal_id) return `/monitoring/removals/${alert.removal_id}`;
  if (isAboutTraffic(alert)) return `/monitoring/lines/${alert.line_id}/traffic`;
  if (alert.kind === 'refresh_failed') return `/monitoring/lines/${alert.line_id}/refresh`;
  if (alert.check_id) return `/monitoring/checks/${alert.check_id}`;
  return alert.line_id ? `/monitoring/lines/${alert.line_id}` : '/monitoring';
}
