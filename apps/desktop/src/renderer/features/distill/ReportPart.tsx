/** The end of a distillation: was it worth it, for whom not, and what did the teacher cost? */
import { type Schemas, unwrap } from '@nexgile/api-client';
import {
  Button,
  Card,
  type Column,
  ConfirmDialog,
  DataTable,
  ErrorState,
  formatNumber,
  Load,
  Notice,
  plural,
  StatusLabel,
  useRequest,
} from '@nexgile/ui';
import { Chart, type ChartAttachment, ChartServicesProvider } from '@nexgile/ui/charts';
import { useState } from 'react';
import { Link } from 'react-router';
import { engine } from '../../app/engine';
import { useLiveReload } from '../../app/live';
import { useFirstOpenPath } from '../../app/open-paths';
import {
  type Report,
  type ReportColumn,
  type ReportView,
  type Run,
  toBase64,
  useAction,
  useNextStep,
} from './data';
import { against, costOfAnswers, passed, ROLES, reportChart, timeOfAnswer } from './reportChart';
import { EachTeacher } from './EachTeacher';
import { GeneralPart, RepairPart } from './GeneralPart';
import { TeacherCost } from './TeacherCost';

type Category = Schemas['DistilReportCategory'];

export function ReportPart({ run, onChanged }: { run: Run; onChanged: () => void }) {
  const report = useRequest(
    (signal) =>
      unwrap(
        engine.GET('/api/v1/distill/runs/{run_id}/report', {
          params: { path: { run_id: run.id } },
          signal,
        }),
      ),
    [run.id],
  );
  useNextStep(run, report.reload);
  useLiveReload(['distill.run', 'evaluation.run'], report.reload);
  const changed = () => {
    report.reload();
    onChanged();
  };
  return (
    <Load state={report} loadingLabel="Loading the comparison">
      {(view) => (
        <>
          {view.report && (
            <Card title="Result">
              <Details run={run} view={view} report={view.report} onChanged={changed} />
            </Card>
          )}
          {view.repair && <RepairPart run={run} report={view.repair} onChanged={changed} />}
          <GeneralPart run={run} view={view} />
          <EachTeacher run={run} teachers={view.teachers} />
          <TeacherCost run={run} cost={view.teacher_cost} />
        </>
      )}
    </Load>
  );
}

function Details(props: { run: Run; view: ReportView; report: Report; onChanged: () => void }) {
  const { run, view, report, onChanged } = props;
  const openPath = useFirstOpenPath();
  const evaluation = openPath('/evaluation');
  const registry = openPath('/registry');
  const [leaving, setLeaving] = useState(false);
  const again = useAction();
  const params = { path: { run_id: run.id } };
  const tested = report.columns.some((it) => it.role === 'student' && it.score !== null);
  const chart = <Chart chart={reportChart} data={{ run, report, evaluation }} />;
  const versionId = run.version_id;
  return (
    <div className="nx-stack">
      {!tested && (
        <Notice tone="info" title={report.headline}>
          The numbers of the student come as soon as its test has ended.
        </Notice>
      )}
      {tested &&
        (versionId === null ? (
          chart
        ) : (
          <ChartServicesProvider services={{ attach: (it) => attach(versionId, it) }}>
            {chart}
          </ChartServicesProvider>
        ))}
      {report.detail && <p>{report.detail}</p>}
      {report.why_no_ratio && <p>{report.why_no_ratio}</p>}
      {report.notes.map((note) => (
        <Notice key={note} tone="warn">
          {note}
        </Notice>
      ))}
      <Columns report={report} evaluation={evaluation} registry={registry} />
      {again.problem && <ErrorState problem={again.problem} compact />}
      {(run.state === 'paused' || view.can_do_without_ordinary) && (
        <div className="ds-actions">
          {run.state === 'paused' && (
            <Button
              variant="primary"
              icon="refresh"
              busy={again.busy}
              onClick={() =>
                void again.run(async () => {
                  await unwrap(
                    engine.POST('/api/v1/distill/runs/{run_id}/go-on', { params, body: {} }),
                  );
                  onChanged();
                })
              }
            >
              Test the student again
            </Button>
          )}
          {view.can_do_without_ordinary && (
            <Button onClick={() => setLeaving(true)}>Do without the ordinary fine-tune</Button>
          )}
        </div>
      )}
      {report.categories.length > 0 && <Categories report={report} />}
      <ConfirmDialog
        open={leaving}
        title="Do without the ordinary fine-tune?"
        confirmLabel="Do without it"
        cancelLabel="Wait for it"
        onClose={() => setLeaving(false)}
        onConfirm={async () => {
          await unwrap(engine.POST('/api/v1/distill/runs/{run_id}/without-ordinary', { params }));
          onChanged();
        }}
      >
        Its training or test stops now. The report then compares the other three models, and does
        not say whether the same was possible without a teacher.
      </ConfirmDialog>
    </div>
  );
}

/** The chart goes into the evidence pack of the student. */
async function attach(versionId: string, chart: ChartAttachment): Promise<void> {
  await unwrap(
    engine.POST('/api/v1/registry/versions/{version_id}/charts', {
      params: { path: { version_id: versionId } },
      body: {
        chart_id: chart.chartId,
        title: chart.title,
        finding: chart.finding,
        png_base64: await toBase64(chart.png),
        table_csv: await chart.csv.text(),
      },
    }),
  );
}

function Columns(props: { report: Report; evaluation: string | null; registry: string | null }) {
  const { report, evaluation, registry } = props;
  const columns: Column<ReportColumn>[] = [
    {
      id: 'model',
      header: 'Model',
      minWidth: 11,
      grow: 2,
      cell: (it) => (
        <>
          <strong>{ROLES[it.role]}</strong>
          {it.name !== ROLES[it.role] && <div className="nx-hint">{it.name}</div>}
          {it.rows !== null && (
            <div className="nx-hint">Learned from {plural(it.rows, 'row', 'rows')}</div>
          )}
        </>
      ),
    },
    {
      id: 'passed',
      header: 'Passed',
      minWidth: 12,
      grow: 3,
      cell: (it) => <Result it={it} />,
    },
    {
      id: 'lead',
      header: 'Distilled student against it',
      minWidth: 11,
      grow: 2,
      cell: (it) =>
        it.role !== 'student' &&
        it.student_lead && (
          <>
            <StudentIs it={it.student_is} />
            <div className="nx-hint">{against(it.student_lead)}</div>
          </>
        ),
    },
    {
      id: 'cost',
      header: 'Cost of 1,000 answers',
      minWidth: 7,
      cell: (it) => it.score && costOfAnswers(it),
    },
    {
      id: 'time',
      header: 'Time for an answer',
      minWidth: 6,
      cell: (it) => it.score && timeOfAnswer(it),
    },
  ];
  if (evaluation !== null || registry !== null)
    columns.push({
      id: 'links',
      header: 'More',
      minWidth: 8,
      cell: (it) => (
        <>
          {evaluation !== null && it.test_run_id !== null && (
            <div>
              <Link
                to={`${evaluation}/runs/${it.test_run_id}`}
                aria-label={`Open the test run: ${ROLES[it.role]}`}
              >
                Open the test run
              </Link>
            </div>
          )}
          {registry !== null && it.version_id !== null && (
            <div>
              <Link
                to={`${registry}/versions/${it.version_id}`}
                aria-label={`Open the version: ${ROLES[it.role]}`}
              >
                Open the version
              </Link>
            </div>
          )}
        </>
      ),
    });
  return (
    <>
      <DataTable
        label="The four models on the same test"
        layout="fit"
        columns={columns}
        rows={report.columns}
        rowId={(it) => it.role}
      />
      <p className="nx-hint">
        All of them answered the same {report.test_set_name}, version{' '}
        {formatNumber(report.test_set_version)}. A difference is in points, with the range that
        holds the true one with 95% confidence.
      </p>
    </>
  );
}

const STATES: Record<
  Exclude<ReportColumn['state'], 'done'>,
  [tone: 'info' | 'quiet', text: string]
> = {
  working: ['info', 'Under way'],
  not_possible: ['quiet', 'Not possible'],
  not_done: ['quiet', 'Not done'],
};

function Result({ it }: { it: ReportColumn }) {
  if (it.score)
    return (
      <>
        {passed(it.score)}
        {it.score.errors > 0 && (
          <div className="nx-hint">
            {plural(it.score.errors, 'answer', 'answers')} ended in an error
          </div>
        )}
      </>
    );
  if (it.state === 'done') return null;
  const [tone, text] = STATES[it.state];
  return (
    <>
      <StatusLabel tone={tone}>{text}</StatusLabel>
      <div className="nx-hint">
        {it.reason} {it.next_step}
      </div>
    </>
  );
}

const FOUND: Record<
  NonNullable<ReportColumn['student_is']>,
  [tone: 'good' | 'warn' | 'quiet', text: string]
> = {
  better: ['good', 'Clearly better'],
  worse: ['warn', 'Clearly worse'],
  no_clear_difference: ['quiet', 'No clear difference'],
  not_enough_cases: ['quiet', 'Too few cases to tell'],
  not_comparable: ['quiet', 'Not comparable'],
};

function StudentIs({ it }: { it: ReportColumn['student_is'] }) {
  if (it === null) return null;
  const [tone, text] = FOUND[it];
  return <StatusLabel tone={tone}>{text}</StatusLabel>;
}

const LOSSES: Record<Category['loss'], [tone: 'good' | 'warn' | 'bad' | 'quiet', text: string]> = {
  worse_than_before: ['bad', 'Worse than before'],
  ordinary_better: ['warn', 'Ordinary fine-tune better'],
  behind_teacher: ['warn', 'Behind the teacher'],
  nothing_clear: ['quiet', 'Nothing clear'],
  better: ['good', 'Better than before'],
};

function Categories({ report }: { report: Report }) {
  const others = report.columns
    .filter((it) => it.score !== null && it.role !== 'student')
    .map((it) => it.role);
  const columns: Column<Category>[] = [
    { id: 'name', header: 'Category', cell: (it) => it.name, minWidth: 9, grow: 2 },
    {
      id: 'loss',
      header: 'Distilled student',
      minWidth: 10,
      grow: 2,
      cell: (it) => {
        const [tone, text] = LOSSES[it.loss];
        return <StatusLabel tone={tone}>{text}</StatusLabel>;
      },
    },
    ...(['student', ...others] as const).map((role) => ({
      id: role,
      header: role === 'student' ? 'It passed' : ROLES[role],
      minWidth: 9,
      cell: (it: Category) => {
        const score = it.scores[role];
        if (!score) return 'not tested';
        return (
          <>
            {passed(score)}
            {role === 'teacher' && it.teacher_name !== null && (
              <div className="nx-hint">{it.teacher_name}</div>
            )}
          </>
        );
      },
    })),
  ];
  return (
    <section aria-label="Categories" className="nx-stack">
      <h3>Categories, the worst first</h3>
      <DataTable
        label="The four models by category"
        layout="fit"
        columns={columns}
        rows={report.categories}
        rowId={(it) => it.name}
      />
    </section>
  );
}
