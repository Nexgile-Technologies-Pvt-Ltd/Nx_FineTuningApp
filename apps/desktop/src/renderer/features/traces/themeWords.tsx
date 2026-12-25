/** The words for failures and their themes. */
import { formatNumber, plural, StatusLabel } from '@nexgile/ui';
import type { Doubt, Failure, Plan, Reason, Theme, Trend } from './failures';

export const REASONS: Record<Reason, string> = {
  rated_bad: 'People rated it bad',
  graded_bad: 'A grader found it bad',
  cut_off: 'Cut off',
  no_answer: 'No answer',
};

const DOUBTS: Record<Doubt, string> = {
  waiting: 'Somebody doubts the grader',
  grader_wrong: 'The grader was wrong',
  grader_right: 'The grader was right',
};

/** Why an answer is in the list. */
export function whyFailed(failure: Failure): string {
  const said = failure.reasons.map((it) => REASONS[it]);
  if (failure.doubt) said.push(DOUBTS[failure.doubt]);
  return said.join('. ') || 'Found good since then';
}

export const PLANS: Record<Plan, string> = {
  data: 'Better training data',
  prompt: 'Another prompt',
  ignore: 'Ignore it',
};

export function PlanLabel({ plan }: { plan: Plan | null }) {
  if (plan === null) return <StatusLabel tone="warn">Not decided</StatusLabel>;
  return <StatusLabel tone={plan === 'ignore' ? 'quiet' : 'info'}>{PLANS[plan]}</StatusLabel>;
}

const TRENDS: Record<Trend, { text: string; tone: 'good' | 'bad' | 'quiet' }> = {
  smaller: { text: 'Smaller', tone: 'good' },
  larger: { text: 'Larger', tone: 'bad' },
  no_clear_change: { text: 'No clear change', tone: 'quiet' },
  too_few: { text: 'Too few answers', tone: 'quiet' },
};

export function TrendLabel({ trend }: { trend: Trend }) {
  return <StatusLabel tone={TRENDS[trend].tone}>{TRENDS[trend].text}</StatusLabel>;
}

export const cases = (count: number) => plural(count, 'case', 'cases');

export function percent(part: number, whole: number): string {
  if (whole === 0) return '–';
  const share = part / whole;
  // "0%" would say that there is none.
  if (part > 0 && share < 0.01) return `< ${formatNumber(0.01, { style: 'percent' })}`;
  return formatNumber(share, { style: 'percent', maximumFractionDigits: 0 });
}

/** The words of the app are in small letters, and a name begins with a large one. */
export function nameOf(theme: Theme): string {
  if (theme.is_renamed || theme.kind !== 'meaning') {
    return theme.kind === 'other' && theme.parent_id ? 'The rest of this theme' : theme.name;
  }
  return theme.name.charAt(0).toLocaleUpperCase() + theme.name.slice(1);
}
