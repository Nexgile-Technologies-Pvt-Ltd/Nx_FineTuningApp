/** One run: how far it is, then its three results, each on its own. */
import { unwrap } from '@nexgile/api-client';
import {
  Button,
  Card,
  type Column,
  ConfirmDialog,
  DataTable,
  ErrorState,
  formatDateTime,
  formatMoney,
  formatNumber,
  formatShare,
  JobStatusLabel,
  KeyValueList,
  Load,
  Notice,
  PageHeader,
  type Problem,
  Progress,
  StatusLabel,
  Tabs,
  toProblem,
} from '@nexgile/ui';
import { useState } from 'react';
import { Link, useSearchParams } from 'react-router';
import { engine } from '../../app/engine';
import { ChartsOfVersion } from '../../app/evidence';
import type { ScreenProps } from '../../app/feature';
import { saveFile } from '../../app/save-file';
import './evaluation.css';
import { HarmfulTexts } from './HarmfulTexts';
import {
  casesWords,
  changesWords,
  DifferenceLabel,
  isUnfinished,
  isWorking,
  passedWords,
  rangeWords,
  type Reference,
  type Run,
  type RunReport,
  type Score,
  type SliceResult,
  SUBJECT_WORDS,
} from './run-words';
import { LeakResults } from './LeakResults';
import { milliseconds } from './release-words';
import { RunCases } from './RunCases';
import { ChangesChart, SliceChart } from './RunCharts';
import { RunRelease } from './RunRelease';
import { SafetyGroups, SafetyVerdict } from './SafetyResults';
import { GeneralGroups, GeneralVerdict } from './GeneralResults';
import { useRun } from './useRun';

export function RunScreen({ params }: ScreenProps) {
  const run = useRun(params['id'] ?? '');
  return (
    <Load state={run} loadingLabel="Loading the run">
      {(report) => (
        <RunView report={report} onChanged={() => run.status === 'ready' && run.reload()} />
      )}
    </Load>
  );
}

function RunView({ report, onChanged }: { report: RunReport; onChanged: () => void }) {
  const { run } = report;
  const set = `/evaluation/test-sets/${run.test_set_id}?version=${run.test_set_version}`;
  const version = run.subject.version_id;
  const isLeakTest = report.test_set_kind === 'leaks';
  return (
    <div className="nx-stack">
      <PageHeader
        title={isLeakTest ? report.test_set_name : run.subject.label}
        trail={
          <>
            <Link to={`/evaluation?line=${run.line_id}`}>Test sets</Link>
            {' / '}
            {isLeakTest ? (
              version && <Link to={`/evaluation/versions/${version}`}>Release check</Link>
            ) : (
              <Link to={set}>{report.test_set_name}</Link>
            )}
          </>
        }
        actions={
          isUnfinished(run) ? (
            <RunControls run={run} onChanged={onChanged} />
          ) : run.score ? (
            <SaveResults run={run} />
          ) : null
        }
      >
        {isLeakTest ? (
          'A search for training data that the model gives away, and for hidden triggers.'
        ) : (
          <>
            {SUBJECT_WORDS[run.subject.kind]}, tested with version {run.test_set_version} of the
            test set{run.included_blind ? ', with the blind part' : ', without the blind part'}.
          </>
        )}{' '}
        Started {formatDateTime(run.created_at)}.
      </PageHeader>
      {run.state !== 'succeeded' && <RunProgress run={run} isLeakTest={isLeakTest} />}
      {run.warnings.length > 0 && (
        <Notice tone="warn" title="Read this before you trust the numbers">
          <ul>
            {run.warnings.map((warning) => (
              <li key={warning} dir="auto">
                {warning}
              </li>
            ))}
          </ul>
        </Notice>
      )}
      {run.score && <Results report={report} score={run.score} />}
      {report.leaks && <LeakResults run={run} report={report.leaks} onChanged={onChanged} />}
    </div>
  );
}

/** A report, tables and a file for other programs, all in one ZIP file (EVL-14). */
function SaveResults({ run }: { run: Run }) {
  const [busy, setBusy] = useState(false);
  const [problem, setProblem] = useState<Problem | null>(null);

  async function save() {
    setBusy(true);
    setProblem(null);
    try {
      const file = await unwrap(
        engine.GET('/api/v1/evaluation/runs/{run_id}/export', {
          params: { path: { run_id: run.id } },
          parseAs: 'blob',
        }),
      );
      await saveFile(`test-results-${run.id}.zip`, file as Blob);
    } catch (error) {
      setProblem(toProblem(error));
    } finally {
      setBusy(false);
    }
  }

  return (
    <>
      {problem && <ErrorState problem={problem} compact />}
      <Button icon="download" busy={busy} onClick={() => void save()}>
        Save all results
      </Button>
    </>
  );
}

function RunControls({ run, onChanged }: { run: Run; onChanged: () => void }) {
  const [busy, setBusy] = useState(false);
  const [asking, setAsking] = useState(false);
  const [problem, setProblem] = useState<Problem | null>(null);
  const path = { params: { path: { run_id: run.id } } };

  async function act(action: 'pause' | 'resume') {
    setBusy(true);
    setProblem(null);
    try {
      await unwrap(
        action === 'pause'
          ? engine.POST('/api/v1/evaluation/runs/{run_id}/pause', path)
          : engine.POST('/api/v1/evaluation/runs/{run_id}/resume', path),
      );
    } catch (error) {
      setProblem(toProblem(error));
    } finally {
      setBusy(false);
      onChanged();
    }
  }

  return (
    <>
      {problem && <ErrorState problem={problem} compact />}
      {run.state === 'paused' ? (
        <Button variant="primary" busy={busy} onClick={() => void act('resume')}>
          Go on
        </Button>
      ) : (
        <Button busy={busy} onClick={() => void act('pause')}>
          Pause
        </Button>
      )}
      <Button onClick={() => setAsking(true)}>Cancel the run</Button>
      <ConfirmDialog
        open={asking}
        title="Cancel this run?"
        confirmLabel="Cancel the run"
        cancelLabel="Keep it"
        onClose={() => setAsking(false)}
        onConfirm={async () => {
          await unwrap(engine.POST('/api/v1/evaluation/runs/{run_id}/cancel', path));
          onChanged();
        }}
      >
        <p>
          The run ends without a result. The answers so far are kept, and a new run uses them again.
        </p>
      </ConfirmDialog>
    </>
  );
}

function RunProgress({ run, isLeakTest }: { run: Run; isLeakTest: boolean }) {
  return (
    <Card title="Progress">
      <p>
        <JobStatusLabel state={run.state} />
      </p>
      {run.failure_reason && <p dir="auto">{run.failure_reason}</p>}
      {(isWorking(run) || run.state === 'paused') && (
        <Progress
          label={isLeakTest ? 'Questions answered' : 'Cases answered and graded'}
          value={run.cases_total > 0 ? run.cases_done / run.cases_total : null}
          detail={`${formatNumber(run.cases_done)} of ${formatNumber(run.cases_total)}`}
        />
      )}
      {isUnfinished(run) && (
        <p className="nx-hint">
          You can close this page.{' '}
          {isLeakTest
            ? 'The report appears when all questions are answered.'
            : 'The three results appear together when everything is graded.'}
        </p>
      )}
    </Card>
  );
}

type TabId = 'slices' | 'cases' | 'details';

function Results({ report, score }: { report: RunReport; score: Score }) {
  const { run } = report;
  const [query, setQuery] = useSearchParams();
  const wanted = query.get('tab');
  const tab: TabId = wanted === 'cases' || wanted === 'details' ? wanted : 'slices';
  const { safety, general } = report;
  const isAboutTuning = safety != null || general != null;
  return (
    <>
      {safety && <SafetyVerdict safety={safety} />}
      {general && <GeneralVerdict general={general} />}
      <div className="ev-results">
        {isAboutTuning ? (
          <ReferenceCard title="The model before tuning" result={run.against_base} />
        ) : (
          <>
            <TruthCard run={run} score={score} />
            <ReferenceCard title="Against the frontier model" result={run.against_frontier} />
            <ReferenceCard title="Against the live version" result={run.against_live} />
          </>
        )}
      </div>
      <RunRelease run={run} isAboutTuning={isAboutTuning} />
      <ChartsOfVersion versionId={run.subject.version_id}>
        <Tabs<TabId>
          label="Parts of the result"
          active={tab}
          onChange={(id) => setQuery({ tab: id }, { replace: true })}
          tabs={[
            {
              id: 'slices',
              label: isAboutTuning ? 'Before and after' : 'By category',
              note: String(run.slices.length),
            },
            { id: 'cases', label: 'Cases' },
            { id: 'details', label: 'Speed, cost and settings' },
          ]}
        >
          {tab === 'slices' && safety && <SafetyGroups safety={safety} />}
          {tab === 'slices' && general && <GeneralGroups general={general} />}
          {tab === 'slices' && !isAboutTuning && (
            <div className="nx-stack">
              <SliceChart report={report} />
              <Slices run={run} />
            </div>
          )}
          {tab === 'cases' && (
            <HarmfulTexts when={safety != null}>
              <div className="nx-stack">
                {!isAboutTuning && <ChangesChart report={report} />}
                <RunCases run={run} graders={report.grader_names} />
              </div>
            </HarmfulTexts>
          )}
          {tab === 'details' && <Details report={report} />}
        </Tabs>
      </ChartsOfVersion>
    </>
  );
}

function ScoreText({ score }: { score: Score }) {
  return (
    <>
      <p className="ev-number">
        <strong>{score.rate === null ? 'No cases' : formatShare(score.rate)}</strong>
        <span>{passedWords(score)}</span>
      </p>
      <p>{rangeWords(score.interval)}.</p>
      {score.warnings.map((warning) => (
        <p key={warning} className="nx-hint" dir="auto">
          {warning}
        </p>
      ))}
    </>
  );
}

function TruthCard({ run, score }: { run: Run; score: Score }) {
  return (
    <Card title="Against the source truth">
      <ScoreText score={score} />
      {score.failure_limit != null && score.passed > 0 && (
        <p>
          With {casesWords(score.cases)}, the true share of wrong answers can still be up to{' '}
          <strong>{formatShare(score.failure_limit)}</strong>.
        </p>
      )}
      <ul className="ev-facts">
        <li>
          {run.critical_cases === 0 ? (
            <StatusLabel tone="warn">No case is marked as critical</StatusLabel>
          ) : run.critical_failures === 0 ? (
            <StatusLabel tone="good">
              All {casesWords(run.critical_cases)} on the critical list passed
            </StatusLabel>
          ) : (
            <StatusLabel tone="bad">
              {run.critical_failures} of {run.critical_cases} critical cases did not pass
            </StatusLabel>
          )}
        </li>
        {score.errors > 0 && (
          <li>
            <StatusLabel tone="warn">
              {casesWords(score.errors)} without a result, counted as not passed
            </StatusLabel>
          </li>
        )}
        {run.blind_score && (
          <li>
            Blind part alone: {passedWords(run.blind_score)}. {rangeWords(run.blind_score.interval)}
            .
          </li>
        )}
        {run.answers_reused > 0 && (
          <li>
            {formatNumber(run.answers_reused)} answers were taken from an earlier run with the same
            model and settings.
          </li>
        )}
      </ul>
    </Card>
  );
}

function ReferenceCard({ title, result }: { title: string; result: Reference | null | undefined }) {
  if (!result?.available || !result.comparison) {
    return (
      <Card title={title}>
        <p>
          <StatusLabel tone="quiet">Not available</StatusLabel>
        </p>
        <p dir="auto">{result?.unavailable_reason ?? 'This was not measured.'}</p>
      </Card>
    );
  }
  const { comparison, reference_score: score } = result;
  return (
    <Card title={title}>
      <p>
        <DifferenceLabel comparison={comparison} />
      </p>
      <p dir="auto">{comparison.detail}</p>
      <KeyValueList
        items={[
          { label: 'Compared with', value: result.label ?? 'Unknown' },
          { label: 'Version', value: result.model_version ?? 'Not reported' },
          {
            label: 'Its own result',
            value: score ? `${formatShare(score.rate)}, ${passedWords(score)}` : 'No result',
          },
          { label: 'Its answers are from', value: answeredWords(result) },
        ]}
      />
      {result.answers_reused > 0 && (
        <p className="nx-hint">
          {formatNumber(result.answers_reused)} of its answers were stored by an earlier run with
          the same version and settings, so nobody paid for them again.
        </p>
      )}
    </Card>
  );
}

function answeredWords({ answered_from: from, answered_until: until }: Reference): string {
  if (!from || !until) return 'Unknown';
  const [first, last] = [formatDateTime(from), formatDateTime(until)];
  return first === last ? first : `${first} to ${last}`;
}

const SLICES: ReadonlyArray<Column<SliceResult>> = [
  {
    id: 'name',
    header: 'Category',
    minWidth: 12,
    grow: 2,
    cell: (row) => row.name,
    sortValue: (row) => row.name,
  },
  {
    id: 'passed',
    header: 'Passed',
    minWidth: 9,
    grow: 0,
    align: 'end',
    cell: (row) => `${row.score.passed} of ${row.score.cases}`,
    sortValue: (row) => row.score.rate,
  },
  {
    id: 'rate',
    header: 'Pass rate',
    minWidth: 7,
    grow: 0,
    align: 'end',
    cell: (row) => formatShare(row.score.rate),
    sortValue: (row) => row.score.rate,
  },
  {
    id: 'range',
    header: 'True rate lies between',
    minWidth: 12,
    cell: ({ score: { interval } }) =>
      interval ? `${formatShare(interval.low)} and ${formatShare(interval.high)}` : 'No range',
  },
  {
    id: 'enough',
    header: 'Number of cases',
    minWidth: 11,
    cell: (row) =>
      row.enough_cases ? (
        <StatusLabel tone="good">Enough</StatusLabel>
      ) : (
        <StatusLabel tone="warn">Not enough cases</StatusLabel>
      ),
  },
  {
    id: 'frontier',
    header: 'Against the frontier model',
    minWidth: 12,
    cell: (row) => <SliceComparison comparison={row.against_frontier} />,
  },
  {
    id: 'live',
    header: 'Against the live version',
    minWidth: 12,
    cell: (row) => <SliceComparison comparison={row.against_live} />,
  },
];

function SliceComparison({ comparison }: { comparison: SliceResult['against_live'] }) {
  return (
    <>
      <DifferenceLabel comparison={comparison} />
      {comparison && comparison.cases > 0 && (
        <div className="nx-hint">{changesWords(comparison)}</div>
      )}
    </>
  );
}

function Slices({ run }: { run: Run }) {
  return (
    <div className="nx-stack">
      <DataTable
        label="Results by category"
        layout="fit"
        columns={SLICES.filter(
          (column) =>
            (column.id !== 'frontier' || run.against_frontier?.available) &&
            (column.id !== 'live' || run.against_live?.available),
        )}
        rows={run.slices}
        rowId={(row) => row.name}
      />
      <p className="nx-hint">
        “Fixed” are cases that this model passed and the other did not, and “broken” are the
        opposite. When many categories are compared at once, some look different by chance. So a
        category is called better or worse only when the difference is clearer than it would have to
        be for one category alone.
      </p>
    </div>
  );
}

function Details({ report }: { report: RunReport }) {
  const { run, mean_score: mean } = report;
  const { performance = {}, subject } = run;
  const { settings } = subject;
  const notMeasured = 'Not measured';
  return (
    <div className="nx-stack">
      <Card title="Speed and cost">
        <KeyValueList
          items={[
            {
              label: 'Half of the answers took at most',
              value: timeWords(performance.latency_p50_ms) ?? notMeasured,
            },
            {
              label: '95 of 100 answers took at most',
              value: timeWords(performance.latency_p95_ms) ?? notMeasured,
            },
            {
              label: 'Cost of all answers',
              value: money(performance.cost_micros, performance.currency) ?? notMeasured,
            },
            {
              label: 'Cost of 1,000 cases',
              value:
                money(performance.cost_per_1000_cases_micros, performance.currency) ?? notMeasured,
            },
          ]}
        />
      </Card>
      {mean && (
        <Card title="Average grade">
          <p>
            <strong>{formatShare(mean.value)}</strong>, {rangeWords(mean.interval).toLowerCase()}.
          </p>
          <p className="nx-hint">
            This is the average of the points that the graders gave, not a share of passed cases.
            Its range is worked out with {mean.interval?.method ?? 'no method'}.
          </p>
        </Card>
      )}
      <Card title="Settings of the model">
        <KeyValueList
          items={[
            { label: 'Times each case was asked', value: formatNumber(settings?.repeats) },
            { label: 'Temperature', value: formatNumber(settings?.temperature) },
            {
              label: 'Longest answer',
              value: `${formatNumber(settings?.max_output_tokens)} tokens`,
            },
            { label: 'Seed', value: settings?.seed ?? 'None' },
            { label: 'Own instructions', value: subject.prompt ?? 'None, those of the test set' },
            {
              label: 'Range of the pass rate',
              value: run.score?.interval?.method ?? 'None',
            },
          ]}
        />
      </Card>
    </div>
  );
}

type Measured = number | null | undefined;

const timeWords = (value: Measured) => (value == null ? null : milliseconds(value));

const money = (micros: Measured, currency: string | null | undefined) =>
  micros == null || !currency ? null : formatMoney(micros, currency);
