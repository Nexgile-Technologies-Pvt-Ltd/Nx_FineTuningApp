/** The results of the checks over time, with the interval of each one. */
import { formatDateTime, formatShare, KeyValueList } from '@nexgile/ui';
import { defineChart } from '@nexgile/ui/charts';
import { Link } from 'react-router';
import { CheckLabel, type LiveCheck, type Part, partName, points, resultWords } from './words';

export interface TrendData {
  lineName: string;
  /** Of one version and one version of the test set, the oldest first. */
  checks: readonly LiveCheck[];
  /** The part of the test set, or null for all cases. */
  part: string | null;
  madeUp: boolean;
}

/** Results of another version, or from other cases, do not belong into one picture. */
export function comparable(checks: readonly LiveCheck[]): LiveCheck[] {
  const newest = checks.find((it) => it.parts && it.parts.length > 0);
  if (!newest) return [];
  return checks
    .filter(
      (it) =>
        it.version_id === newest.version_id &&
        (it.state === 'not_run' ||
          (it.test_set_id === newest.test_set_id &&
            it.test_set_version === newest.test_set_version)),
    )
    .filter((it) => it.state !== 'skipped' && it.ended_at)
    .reverse();
}

const partOf = (check: LiveCheck, name: string | null): Part | undefined =>
  check.parts?.find((it) => (it.name ?? null) === name);

const asTime = (check: LiveCheck) => Date.parse(check.started_at ?? check.due_at);

export const trendChart = defineChart<TrendData>({
  id: 'live-checks',
  question: 'Does the live version still answer as well as at its release?',
  headline: ({ checks, part }) => {
    const measured = checks.filter((it) => partOf(it, part));
    const last = measured.at(-1);
    const now = last && partOf(last, part);
    if (!last || !now) {
      return { finding: 'There is no result yet', action: null, tone: 'info' };
    }
    const latest = checks.at(-1);
    if (latest?.state === 'not_run') {
      return {
        finding: `The last check did not run. Before that, ${formatShare(now.rate)} of ${now.cases} cases were right`,
        action: 'Repair what stopped the check, then start it again.',
        tone: 'bad',
      };
    }
    if (now.change == null || now.start_rate == null) {
      return {
        finding: `${resultWords(now)} of ${now.cases} cases are right. Later checks are compared with this result`,
        action: null,
        tone: 'info',
      };
    }
    const worse = now.trend === 'worse';
    const fell = now.change < 0 ? 'fewer' : 'more';
    return {
      finding: `${partName(now)}: ${formatShare(now.rate)} are right now, and it was ${formatShare(now.start_rate)} at the start (${points(now.change)}, ${fell} right answers)`,
      action: worse ? 'Open the last check, and look at the cases that fail now.' : null,
      tone: worse ? 'bad' : 'info',
      ...(now.change_low != null && now.change_high != null
        ? { difference: { low: now.change_low, high: now.change_high } }
        : {}),
    };
  },
  source: ({ lineName, checks, part, madeUp }) => {
    const last = checks.at(-1);
    return {
      name: `Checks of ${lineName}, ${last?.version_name ?? ''}`,
      datasetVersion: last?.test_set_id
        ? `Test set ${last.test_set_id}, version ${last.test_set_version}`
        : null,
      timeRange:
        checks[0] && last
          ? {
              from: new Date(asTime(checks[0])).toISOString(),
              to: new Date(asTime(last)).toISOString(),
            }
          : null,
      sampleSize: Math.max(0, ...checks.map((it) => partOf(it, part)?.cases ?? 0)),
      unit: ['case', 'cases'],
      madeUp,
    };
  },
  plot: ({ checks, part }) => {
    const start = checks.map((it) => partOf(it, part)?.start_rate).find((it) => it != null);
    return {
      kind: 'interval',
      x: { label: 'When the check ran', kind: 'time' },
      y: {
        label: 'Share of right answers',
        kind: 'number',
        format: formatShare,
      },
      series: [
        {
          id: 'result',
          name: part ?? 'All cases',
          marks: checks.map((it) => {
            const found = partOf(it, part);
            return {
              id: it.id,
              x: asTime(it),
              y: found?.rate ?? null,
              low: found?.low ?? null,
              high: found?.high ?? null,
              tone: found?.trend === 'worse' ? ('bad' as const) : ('normal' as const),
              ...(found ? { count: found.cases } : { note: 'did not run' }),
              ...(found?.trend === 'worse' ? { note: 'clearly worse' } : {}),
            };
          }),
        },
      ],
      references:
        start == null ? [] : [{ axis: 'y', at: start, label: `Start ${formatShare(start)}` }],
    };
  },
  behind: ({ index }, { checks, part }) => {
    const check = checks[index];
    const found = check && partOf(check, part);
    return (
      check && (
        <KeyValueList
          items={[
            { label: 'Check', value: <CheckLabel check={check} /> },
            { label: 'Started', value: formatDateTime(check.started_at) },
            { label: 'Result', value: found ? resultWords(found) : (check.reason ?? 'None') },
            {
              label: 'All parts',
              value: <Link to={`/monitoring/checks/${check.id}`}>Open the check</Link>,
            },
          ]}
        />
      )
    );
  },
});
