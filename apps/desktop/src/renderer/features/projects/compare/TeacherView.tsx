/** How closely a student follows its teacher, by category and by training step (VIS-12). */
import { type Schemas, unwrap } from '@nexgile/api-client';
import {
  Button,
  Card,
  EmptyState,
  formatNumber,
  formatShare,
  KeyValueList,
  Load,
  Notice,
  plural,
  SampleDataNotice,
  SelectField,
  SidePanel,
  Toolbar,
  useRequest,
} from '@nexgile/ui';
import {
  type AgreementPart,
  Chart,
  type OpenedAgreement,
  PARTS,
  TEACHER_FOLLOWED,
  teacherAgreementChart,
  teacherStepsChart,
} from '@nexgile/ui/charts';
import { useMemo, useState } from 'react';
import { Link } from 'react-router';
import { engine } from '../../../app/engine';
import { ChartsOfVersion } from '../../../app/evidence';
import { useLiveReload } from '../../../app/live';
import type { Line } from '../words';
import { agreementData, partOf, stepsData, type Taught } from './data';
import { PairedCases } from './PairedCases';

const TOPICS = ['distill.run.changed', 'evaluation.run.finished'];

const partName = (part: AgreementPart) => PARTS.find((one) => one.id === part)?.name ?? part;

export function TeacherView(props: {
  line: Line;
  runId: string | null;
  onRun: (id: string) => void;
}) {
  const { line, runId, onRun } = props;
  const found = useRequest(
    (signal) =>
      unwrap(
        engine.GET('/api/v1/projects/lines/{line_id}/student-and-teacher', {
          params: { path: { line_id: line.id }, query: runId ? { run_id: runId } : {} },
          signal,
        }),
      ),
    [line.id, runId],
  );
  useLiveReload(TOPICS, found.reload);
  return (
    <Card title="A student and its teacher">
      <Load state={found} loadingLabel="Comparing the student with its teacher">
        {(data) =>
          data.run_id === null ? (
            <Nothing why={data.no_cases} />
          ) : (
            <Both data={data} onRun={onRun} />
          )
        }
      </Load>
    </Card>
  );
}

const PLACES = [
  ['/distill/runs/', 'Open the distillation'],
  ['/distill', 'Open the distillations'],
  ['/evaluation', 'Open the test set'],
  ['/training', 'Open the training'],
] as const;

const linkWords = (path: string) => PLACES.find(([start]) => path.startsWith(start))?.[1] ?? 'Open';

function Nothing({ why }: { why: Schemas['Missing'] | null }) {
  if (!why) return null;
  return (
    <EmptyState
      title={why.reason}
      {...(why.screen_path
        ? { action: <Link to={why.screen_path}>{linkWords(why.screen_path)}</Link> }
        : {})}
    >
      {why.next_step}
    </EmptyState>
  );
}

function Both({ data, onRun }: { data: Taught; onRun: (id: string) => void }) {
  const agreement = useMemo(() => agreementData(data), [data]);
  const steps = useMemo(() => stepsData(data), [data]);
  const charts = useMemo(
    () => ({
      agreement: teacherAgreementChart((opened) => <CasesOf opened={opened} data={data} />),
      steps: teacherStepsChart((step) => <AboutStep step={step} data={data} />),
    }),
    [data],
  );
  return (
    <div className="nx-stack">
      {data.is_sample_data && <SampleDataNotice />}
      {data.runs.length > 1 && (
        <Toolbar label="Which distillation">
          <SelectField
            label="Distillation"
            value={data.run_id ?? ''}
            options={data.runs.map((run) => ({ value: run.id, label: run.name }))}
            onChange={onRun}
          />
        </Toolbar>
      )}
      {agreement ? (
        <>
          <ChartsOfVersion versionId={data.student_version_id}>
            <Chart chart={charts.agreement} data={agreement} />
          </ChartsOfVersion>
          <OnlyStudent data={data} />
        </>
      ) : (
        <Nothing why={data.no_cases} />
      )}
      {data.steps.length > 0 || data.token_steps.length > 0 ? (
        <ChartsOfVersion versionId={data.student_version_id}>
          <Chart chart={charts.steps} data={steps} />
        </ChartsOfVersion>
      ) : (
        data.no_steps?.reason !== data.no_cases?.reason && <Nothing why={data.no_steps} />
      )}
      {!data.has_token_scores && (agreement || data.steps.length > 0) && (
        <Notice tone="info" title="Only the written answers are compared">
          This training has no token scores of the teacher, which say how likely the teacher finds
          each token. Without them nobody can say how often both would write the same token next.
        </Notice>
      )}
    </div>
  );
}

/** The cases where the student went beyond its teacher. */
function OnlyStudent({ data }: { data: Taught }) {
  const [open, setOpen] = useState(false);
  const count = data.overall?.only_student ?? 0;
  const where = data.slices
    .filter((slice) => slice.only_student > 0)
    .toSorted((a, b) => b.only_student - a.only_student);
  return (
    <section className="nx-stack" aria-labelledby="compare-only-student">
      <h3 id="compare-only-student">Where the student is right, and the teacher is wrong</h3>
      {count === 0 ? (
        <p>There is no such case.</p>
      ) : (
        <>
          <p>
            {plural(count, 'case', 'cases')}:{' '}
            <span dir="auto">
              {where.map((slice) => `${slice.name} ${formatNumber(slice.only_student)}`).join(', ')}
            </span>
          </p>
          <div>
            <Button onClick={() => setOpen(true)}>Show these cases</Button>
          </div>
        </>
      )}
      <SidePanel
        open={open}
        title="The student is right, and the teacher is wrong"
        onClose={() => setOpen(false)}
      >
        <CasesOf opened={{ part: 'only_student', slice: null }} data={data} />
      </SidePanel>
    </section>
  );
}

function CasesOf({ opened, data }: { opened: OpenedAgreement; data: Taught }) {
  const { part, slice } = opened;
  if (!data.student_run_id || !data.teacher_run_id) return null;
  return (
    <>
      <h3>
        {partName(part)}
        {slice && `: ${slice}`}
      </h3>
      <PairedCases
        first={{ runId: data.student_run_id, name: data.student ?? 'Student' }}
        second={{ runId: data.teacher_run_id, name: data.teacher ?? 'Teacher' }}
        slice={slice}
        wanted={(one) => partOf(one) === part}
      />
    </>
  );
}

function AboutStep({ step, data }: { step: number; data: Taught }) {
  const found = data.steps.find((one) => one.step === step);
  const same = data.token_steps.find((one) => one.step === step);
  return (
    <div className="nx-stack">
      <KeyValueList
        items={[
          { label: 'Training step', value: formatNumber(step) },
          ...(found
            ? [
                { label: TEACHER_FOLLOWED.name, value: formatShare(found.likelihood) },
                {
                  label: 'Validation loss',
                  value: formatNumber(-Math.log(found.likelihood), { maximumFractionDigits: 3 }),
                },
              ]
            : []),
          ...(same ? [{ label: 'Same first choice', value: formatShare(same.same) }] : []),
          {
            label: found ? 'Held-back answers' : 'Held-back questions',
            value: data.held_back_rows === null ? 'Not known' : formatNumber(data.held_back_rows),
          },
          {
            label: 'Kept',
            value: (found ?? same)?.is_result ? 'The student of this step was kept' : 'No',
          },
        ]}
      />
      {data.training_run_id && (
        <p>
          <Link to={`/training/runs/${data.training_run_id}`}>Open the training</Link>
        </p>
      )}
      {data.run_id && (
        <p>
          <Link to={`/distill/runs/${data.run_id}`}>
            Open the distillation, with the answers of the teacher
          </Link>
        </p>
      )}
    </div>
  );
}
