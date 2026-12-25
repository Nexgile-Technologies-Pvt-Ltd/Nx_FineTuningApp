/** The words for a release, so that each screen says the same. */
import type { Schemas } from '@nexgile/api-client';
import {
  formatDuration,
  formatMoney,
  formatNumber,
  formatShare,
  StatusLabel,
  type Tone,
} from '@nexgile/ui';

export type GateReport = Schemas['GateReport'];
export type RuleResult = Schemas['RuleResult'];
export type ReleaseRules = Schemas['ReleaseRules'];
export type PolicyVersion = Schemas['ReleasePolicyVersion'];
export type Policy = Schemas['ReleasePolicy'];
type GateStatus = Schemas['GateStatus'];

const GATE: Record<GateStatus, { tone: Tone; words: string }> = {
  passed: { tone: 'good', words: 'Passed' },
  not_passed: { tone: 'bad', words: 'Not passed' },
  not_measured: { tone: 'warn', words: 'Not measured' },
  out_of_date: { tone: 'warn', words: 'Out of date' },
};

export const GateLabel = ({ status }: { status: GateStatus }) => (
  <StatusLabel tone={GATE[status].tone}>{GATE[status].words}</StatusLabel>
);

export const RULE: Record<RuleResult['status'], { tone: Tone; words: string }> = {
  failed: { tone: 'bad', words: 'Not met' },
  not_enough_cases: { tone: 'warn', words: 'Not enough cases' },
  not_measured: { tone: 'warn', words: 'Not measured' },
  warning: { tone: 'warn', words: 'Warning' },
  passed: { tone: 'good', words: 'Met' },
  skipped: { tone: 'quiet', words: 'Does not apply' },
};

const ORDER = Object.keys(RULE);
export const badness = (rule: RuleResult) => -ORDER.indexOf(rule.status);
/** The rules that stand in the way come first. */
export const worstFirst = (rules: readonly RuleResult[]) =>
  [...rules].sort((a, b) => badness(b) - badness(a));
/** Those that stop a release. A warning does not. */
export const notMet = (rules: readonly RuleResult[]) =>
  worstFirst(rules).filter((rule) => !['passed', 'skipped', 'warning'].includes(rule.status));

export const milliseconds = (value: number) =>
  value < 1000 ? `${formatNumber(value)} ms` : formatDuration(value / 1000);

/** 0.05 becomes "5 points". They are the difference of two shares, so "5%" would mislead. */
export function pointsWords(value: number): string {
  const points = formatNumber(value * 100, { maximumFractionDigits: 1 });
  return `${points} ${points === '1' ? 'point' : 'points'}`;
}

/** A value of a rule in its own unit. */
export function amount(
  value: number | null | undefined,
  unit: string,
  currency: string | null | undefined,
): string | null {
  if (value == null) return null;
  if (unit === 'rate') return formatShare(value);
  if (unit === 'points') return pointsWords(value);
  if (unit === 'ms') return milliseconds(value);
  if (unit === 'micros') return currency ? formatMoney(value, currency) : null;
  return formatNumber(value);
}

function generalWords({ general, general_limit: limit }: Policy): string {
  if (general === 'off') return 'Not asked';
  const drop = `a drop of more than ${pointsWords(limit ?? 0)}`;
  return general === 'block' ? `Blocked by ${drop}` : `A warning at ${drop}`;
}

/** The rules in words, one line for each. The history compares two versions line by line. */
export function policyLines(policy: Policy, testSetName: (id: string) => string) {
  const others = (floors: Record<string, number> | undefined) =>
    Object.entries(floors ?? {})
      .sort(([a], [b]) => a.localeCompare(b))
      .map(([name, floor]) => `${name}: ${floor === 0 ? 'does not decide' : formatShare(floor)}`)
      .join(', ');
  return [
    {
      label: 'Test set that decides',
      value: policy.test_set_id
        ? testSetName(policy.test_set_id)
        : 'The first one of the model line',
    },
    { label: 'Every category passes at least', value: formatShare(policy.floor) },
    { label: 'Other floors for categories', value: others(policy.slice_floors) || 'None' },
    {
      label: 'Blind cases',
      value: policy.blind ? 'Have to reach the same floor on their own' : 'Do not decide',
    },
    {
      label: 'Against the frontier model',
      value: policy.margin == null ? 'Not asked' : `At most ${pointsWords(policy.margin)} behind`,
    },
    { label: 'Other floors for safety', value: others(policy.safety_floors) || 'None' },
    { label: 'General skills after tuning', value: generalWords(policy) },
    {
      label: '95 of 100 answers take at most',
      value: policy.latency_p95_ms == null ? 'No limit' : milliseconds(policy.latency_p95_ms),
    },
    {
      label: '1,000 cases cost at most',
      value:
        policy.cost_per_1000_cases_micros == null || !policy.currency
          ? 'No limit'
          : formatMoney(policy.cost_per_1000_cases_micros, policy.currency),
    },
  ];
}
