/** Was it worth it? Four models on the same test, each with its interval (DST-7). */
import { formatDuration, formatMoney, formatNumber, formatShare, KeyValueList } from '@nexgile/ui';
import { type ChartSpec, defineChart, type Headline, type Mark } from '@nexgile/ui/charts';
import { Link } from 'react-router';
import { big, type Report, type ReportColumn, type Run } from './data';

export interface ReportData {
  run: Run;
  report: Report;
  /** Where the test runs are, or null when that module is not on. */
  evaluation: string | null;
}

export const ROLES: Readonly<Record<ReportColumn['role'], string>> = {
  untuned: 'Untuned student',
  ordinary: 'Ordinary fine-tune',
  student: 'Distilled student',
  teacher: 'Teacher',
};

const TONES: Record<NonNullable<Report['verdict']>, Headline['tone']> = {
  incomplete: 'warn',
  student_worse: 'bad',
  ordinary_better: 'warn',
  not_better: 'warn',
  ordinary_as_good: 'warn',
  better_than_teacher: 'warn',
  gap_closed: 'good',
  better: 'good',
};

const isDone = (it: ReportColumn): it is Done => it.score !== null;
type Done = ReportColumn & { score: NonNullable<ReportColumn['score']> };

/** "180 of 200 (90%)". */
export const passed = (score: { passed: number; cases: number; rate: number }) =>
  `${formatNumber(score.passed)} of ${formatNumber(score.cases)} (${formatShare(score.rate)})`;

/** "+12 points, +5 to +19": the distilled student minus the other. */
export function against(lead: NonNullable<ReportColumn['student_lead']>): string {
  const signed = (value: number) => formatNumber(value, { signDisplay: 'exceptZero' });
  const unit = Math.abs(lead.points) === 1 ? 'point' : 'points';
  return `${signed(lead.points)} ${unit}, ${signed(lead.low)} to ${signed(lead.high)}`;
}

/** The words are those of the engine, so the chart never says something else. */
export function reportHeadline({ report }: ReportData): Headline {
  return {
    finding: report.headline.replace(/\.$/, ''),
    action: report.next_step || null,
    tone: report.verdict === null ? 'info' : TONES[report.verdict],
  };
}

export const reportChart: ChartSpec<ReportData> = defineChart<ReportData>({
  id: 'distillation-report',
  question: 'Was the distillation worth it?',
  headline: reportHeadline,
  source: ({ run, report }) => ({
    name: `Tests of “${run.name}”`,
    datasetVersion: `${report.test_set_name}, version ${report.test_set_version}`,
    timeRange: null,
    sampleSize: Math.max(0, ...report.columns.map((it) => it.score?.cases ?? 0)),
    unit: ['case', 'cases'],
    madeUp: run.sample,
    sampleNote:
      'Each range holds the true share with 95% confidence. The models are compared case by case, so ranges that overlap can still differ clearly',
  }),
  plot: ({ report }) => ({
    kind: 'interval',
    horizontal: true,
    x: { label: 'Model', kind: 'category' },
    y: { label: 'Share of cases that pass', kind: 'number', format: formatShare, domain: [0, 1] },
    series: [
      {
        id: 'passed',
        name: 'Passed',
        marks: report.columns.filter(isDone).map(
          (it): Mark => ({
            id: it.role,
            x: ROLES[it.role],
            y: it.score.rate,
            low: it.low,
            high: it.high,
            count: it.score.cases,
            tone: it.role === 'student' ? 'normal' : 'muted',
          }),
        ),
      },
    ],
  }),
  behind: ({ index }, { report, evaluation }) => {
    const column = report.columns.filter(isDone)[index];
    if (!column) return null;
    return (
      <div className="nx-stack">
        <KeyValueList
          items={[
            { label: 'Model', value: column.name },
            { label: 'Passed', value: passed(column.score) },
            ...(column.student_lead && column.role !== 'student'
              ? [{ label: 'The distilled student against it', value: against(column.student_lead) }]
              : []),
            { label: 'Cost of 1,000 answers', value: costOfAnswers(column) },
            { label: 'Time for an answer', value: timeOfAnswer(column) },
          ]}
        />
        {evaluation !== null && column.test_run_id !== null && (
          <Link to={`${evaluation}/runs/${column.test_run_id}`}>Open its answers</Link>
        )}
      </div>
    );
  },
});

export function costOfAnswers(column: ReportColumn): string {
  const micros = big(column.cost_per_1000_micros);
  return micros === null || column.currency === null
    ? 'not known'
    : formatMoney(micros, column.currency);
}

/** Half of the answers were faster. */
export function timeOfAnswer(column: ReportColumn): string {
  const ms = column.latency_p50_ms;
  if (ms === null) return 'not known';
  if (ms < 1000) return `${formatNumber(ms)} ms`;
  if (ms < 60_000) return `${formatNumber(ms / 1000, { maximumFractionDigits: 1 })} s`;
  return formatDuration(ms / 1000);
}
