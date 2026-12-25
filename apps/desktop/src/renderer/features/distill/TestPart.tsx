/** The test of the teacher and the untuned student: how it goes, what it says and what to do. */
import { type Schemas, unwrap } from '@nexgile/api-client';
import {
  Button,
  Card,
  CheckboxField,
  type Column,
  DataTable,
  Dialog,
  ErrorState,
  Form,
  formatNumber,
  formatShare,
  JobStatusLabel,
  Load,
  Notice,
  StatusLabel,
  useForm,
  useRequest,
} from '@nexgile/ui';
import { useEffect, useState } from 'react';
import { Link } from 'react-router';
import { engine } from '../../app/engine';
import { useLiveReload } from '../../app/live';
import { useFirstOpenPath } from '../../app/open-paths';
import { type Run, useAction } from './data';
import { OverruleDialog, Overruled } from './Overrule';
import { partInWords, points, promptsInWords } from './words';

export type TestView = Schemas['DistilTestView'];
type Result = Schemas['DistilTestResult'];
type Category = Schemas['DistilCategory'];
type Score = Schemas['DistilScore'];

/** The engine says when a test has ended, and not how far it is. */
const LOOK_AGAIN_MS = 3000;

export function TestPart({ run, onChanged }: { run: Run; onChanged: () => void }) {
  const test = useRequest(
    (signal) =>
      unwrap(
        engine.GET('/api/v1/distill/runs/{run_id}/test', {
          params: { path: { run_id: run.id } },
          signal,
        }),
      ),
    [run.id],
  );
  const { reload } = test;
  useLiveReload(['distill.run', 'evaluation.run'], reload);
  const goesOn = run.step === 'test' && (run.state === 'running' || run.state === 'queued');
  useEffect(() => {
    if (!goesOn) return undefined;
    const timer = setInterval(reload, LOOK_AGAIN_MS);
    return () => clearInterval(timer);
  }, [goesOn, reload]);
  return (
    <Card title={run.teachers.length > 1 ? 'Test of all models' : 'Test of both models'}>
      <Load state={test} loadingLabel="Loading the test">
        {(data) => (
          <Details
            run={run}
            test={data}
            onChanged={() => {
              reload();
              onChanged();
            }}
          />
        )}
      </Load>
    </Card>
  );
}

function Details(props: { run: Run; test: TestView; onChanged: () => void }) {
  const { run, test, onChanged } = props;
  const [open, setOpen] = useState<'overrule' | 'categories' | null>(null);
  const again = useAction();
  const { result } = test;
  const done = () => {
    setOpen(null);
    onChanged();
  };
  return (
    <div className="nx-stack">
      {result && (
        <Notice tone={TONES[result.outcome]} title={result.headline}>
          <p>{result.detail}</p>
          {result.next_step && <p>{result.next_step}</p>}
        </Notice>
      )}
      {test.overruled && <Overruled it={test.overruled} />}
      {result?.notes.map((note) => (
        <Notice key={note} tone="warn">
          {note}
        </Notice>
      ))}
      <Both run={run} test={test} />
      {result && result.categories.length > 0 && (
        <DataTable
          label={test.teachers.length > 1 ? 'All models by category' : 'Both models by category'}
          layout="fit"
          columns={CATEGORY_COLUMNS}
          rows={result.categories}
          rowId={(it) => it.name}
        />
      )}
      {result && !result.paired && (
        <p className="nx-hint">
          The interval comes from the two scores. It is wider than a comparison case by case, so it
          never says “clearly better” too early.
        </p>
      )}
      {again.problem && <ErrorState problem={again.problem} compact />}
      {(test.can_test_again || test.can_be_overruled) && (
        <div className="ds-actions">
          {result && result.offer.length > 0 && test.can_test_again && (
            <Button variant="primary" onClick={() => setOpen('categories')}>
              Go on with some categories
            </Button>
          )}
          {test.can_test_again && (
            <Button
              icon="refresh"
              busy={again.busy}
              onClick={() =>
                void again.run(async () => {
                  await unwrap(
                    engine.POST('/api/v1/distill/runs/{run_id}/test-again', {
                      params: { path: { run_id: run.id } },
                    }),
                  );
                  onChanged();
                })
              }
            >
              Test again
            </Button>
          )}
          {test.can_be_overruled && (
            <Button onClick={() => setOpen('overrule')}>Overrule this</Button>
          )}
        </div>
      )}
      {open === 'overrule' && (
        <OverruleDialog runId={run.id} onClose={() => setOpen(null)} onDone={done} />
      )}
      {open === 'categories' && result && (
        <CategoriesDialog
          runId={run.id}
          result={result}
          onClose={() => setOpen(null)}
          onDone={done}
        />
      )}
    </div>
  );
}

const TONES: Record<Result['outcome'], 'good' | 'warn' | 'bad'> = {
  passed: 'good',
  student_good_enough: 'warn',
  teacher_fails: 'bad',
  gap_too_small: 'warn',
  not_enough_cases: 'warn',
  some_categories: 'warn',
  incomplete: 'warn',
};

interface SideRow {
  id: string;
  role: string;
  name: string;
  run: TestView['teacher'];
  score: Score | null;
}

function Both({ run, test }: { run: Run; test: TestView }) {
  const evaluation = useFirstOpenPath()('/evaluation');
  const { result } = test;
  const several = test.teachers.length > 1;
  const rows: SideRow[] = [
    ...(several
      ? test.teachers.map((it) => ({
          id: it.name,
          role: `Teacher for ${partInWords(it)}`,
          name: it.name,
          run: it.test,
          score: result && scoreOf(it.name, result),
        }))
      : [
          {
            id: 'teacher',
            role: 'Teacher',
            name: run.teacher_name,
            run: test.teacher,
            score: result?.teacher ?? null,
          },
        ]),
    {
      id: 'student',
      role: 'Untuned student',
      name: run.student_name,
      run: test.student,
      score: result?.student ?? null,
    },
  ];
  const columns: Column<SideRow>[] = [
    { id: 'role', header: 'Role', cell: (it) => it.role },
    { id: 'name', header: 'Model', cell: (it) => it.name },
    { id: 'state', header: 'Test', cell: (it) => <HowItGoes it={it.run} /> },
    { id: 'passed', header: 'Passed', cell: (it) => (it.score ? passed(it.score) : '') },
    { id: 'errors', header: 'Errors', cell: (it) => it.score && formatNumber(it.score.errors) },
  ];
  if (evaluation)
    columns.push({
      id: 'link',
      header: 'Answers',
      cell: (it) =>
        it.run && (
          <Link
            to={`${evaluation}/runs/${it.run.run_id}`}
            aria-label={`Open the test run of ${it.name}`}
          >
            Open the test run
          </Link>
        ),
    });
  return (
    <>
      <DataTable
        label={several ? 'Test of all models' : 'Test of both models'}
        layout="fit"
        columns={columns}
        rows={rows}
        rowId={(it) => it.id}
      />
      {several && result && (
        <p>
          Each teacher answered the whole test set, and counts only in its own categories. Together
          they passed {passed(result.teacher)}.
        </p>
      )}
    </>
  );
}

/** What a teacher passed in its own categories. */
function scoreOf(teacher: string, result: Result): Score | null {
  const own = result.categories.filter((it) => it.teacher_name === teacher);
  const sum = (part: 'cases' | 'passed' | 'errors') =>
    own.reduce((all, it) => all + it.teacher[part], 0);
  const cases = sum('cases');
  if (cases === 0) return null;
  return { cases, passed: sum('passed'), errors: sum('errors'), rate: sum('passed') / cases };
}

function HowItGoes({ it }: { it: TestView['teacher'] }) {
  if (it === null) return <StatusLabel tone="quiet">Not started</StatusLabel>;
  const going = it.state === 'running' && it.cases_total > 0;
  return (
    <>
      <JobStatusLabel state={it.state} />
      {going && (
        <div className="nx-hint">
          {formatNumber(it.cases_done)} of {formatNumber(it.cases_total)} cases
        </div>
      )}
      {it.waits_for && <div className="nx-hint">{it.waits_for}</div>}
    </>
  );
}

const passed = (score: Score) =>
  `${formatNumber(score.passed)} of ${formatNumber(score.cases)} (${formatShare(score.rate)})`;

const FINDINGS: Record<Category['finding'], { tone: 'good' | 'warn' | 'quiet'; text: string }> = {
  better: { tone: 'good', text: 'Teacher clearly better' },
  not_better: { tone: 'quiet', text: 'No clear gap' },
  worse: { tone: 'warn', text: 'Teacher clearly worse' },
  teacher_fails: { tone: 'warn', text: 'Teacher below the floor' },
  too_few_cases: { tone: 'quiet', text: 'Too few cases' },
};

const CATEGORY_COLUMNS: ReadonlyArray<Column<Category>> = [
  { id: 'name', header: 'Category', cell: (it) => it.name },
  {
    id: 'finding',
    header: 'What it shows',
    cell: (it) => (
      <StatusLabel tone={FINDINGS[it.finding].tone}>{FINDINGS[it.finding].text}</StatusLabel>
    ),
  },
  {
    id: 'teacher',
    header: 'Teacher',
    cell: (it) => (
      <>
        {passed(it.teacher)}
        {it.teacher_name !== null && <div className="nx-hint">{it.teacher_name}</div>}
      </>
    ),
  },
  { id: 'student', header: 'Untuned student', cell: (it) => passed(it.student) },
  {
    id: 'gap',
    header: 'Gap',
    cell: (it) => `${points(it.gap.points)}, ${it.gap.low} to ${it.gap.high}`,
  },
  { id: 'prompts', header: 'Prompts', align: 'end', cell: (it) => formatNumber(it.prompts) },
];

function CategoriesDialog(props: {
  runId: string;
  result: Result;
  onClose: () => void;
  onDone: () => void;
}) {
  const { runId, result, onClose, onDone } = props;
  const [chosen, setChosen] = useState<readonly string[]>(result.offer);
  const count = result.categories
    .filter((it) => chosen.includes(it.name))
    .reduce((sum, it) => sum + it.prompts, 0);
  const form = useForm({
    initial: {},
    onSubmit: async () => {
      await unwrap(
        engine.POST('/api/v1/distill/runs/{run_id}/categories', {
          params: { path: { run_id: runId } },
          body: { categories: [...chosen] },
        }),
      );
      onDone();
    },
  });
  return (
    <Dialog open title="Go on with some categories" onClose={onClose}>
      <Form
        form={form}
        submitLabel="Go on with these"
        blockedReason={chosen.length === 0 ? 'Choose at least one category.' : null}
        onCancel={onClose}
      >
        <p>
          Only prompts of these categories are then answered. In them the test shows that the
          teacher is clearly better than the student.
        </p>
        {result.offer.map((name) => (
          <CheckboxField
            key={name}
            label={name}
            checked={chosen.includes(name)}
            onChange={(on) =>
              setChosen((old) => (on ? [...old, name] : old.filter((it) => it !== name)))
            }
          />
        ))}
        <p className="nx-hint">
          At most {promptsInWords(count)}. A sample that you chose stays a sample.
        </p>
      </Form>
    </Dialog>
  );
}
