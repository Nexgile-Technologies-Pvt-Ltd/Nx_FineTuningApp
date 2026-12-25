/**
 * The test of the graders of reinforcement tuning (TRN-13). The graders themselves are built in
 * Evaluation, for a test set. Here they get right answers, bad answers and planted tricks, and a
 * run may use them only after they passed.
 */
import { type Schemas, unwrap } from '@nexgile/api-client';
import {
  Button,
  Card,
  type Column,
  DataTable,
  EmptyState,
  ErrorState,
  Form,
  formatDateTime,
  formatNumber,
  type FormState,
  Load,
  Notice,
  PageHeader,
  plural,
  RadioField,
  SelectField,
  TextAreaField,
  useForm,
  useRequest,
} from '@nexgile/ui';
import { useState } from 'react';
import { Link } from 'react-router';
import { engine } from '../../app/engine';
import type { ScreenProps } from '../../app/feature';
import { useFirstOpenPath } from '../../app/open-paths';
import { placeOf } from './data';
import { WithLine } from './WithLine';
import './training.css';

export type GraderTest = Schemas['GraderTestView'];
type Outcome = GraderTest['outcomes'][number];
type Example = Schemas['ExampleBody'];

/** The engine takes at most this many answers of a person in one test. */
const MOST_EXAMPLES = 50;

export function GradersScreen(props: ScreenProps) {
  return (
    <WithLine path="/training/graders" screen={props}>
      {(projectId, lineId) => <Graders projectId={projectId} lineId={lineId} />}
    </WithLine>
  );
}

function Graders({ projectId, lineId }: { projectId: string; lineId: string }) {
  const [shown, setShown] = useState<GraderTest | null>(null);
  const tests = useRequest(
    (signal) =>
      unwrap(
        engine.GET('/api/v1/training/graders/tests', {
          params: { query: { line_id: lineId } },
          signal,
        }),
      ),
    [lineId],
  );
  return (
    <div className="nx-stack">
      <PageHeader
        title="Test the graders"
        trail={<Link to={`/training?${placeOf(projectId, lineId)}`}>Training</Link>}
      >
        Reinforcement tuning learns whatever the graders reward. A grader with a gap teaches the
        gap. So before a run may use them, the graders of a test set get the right answers of your
        dataset, your own good and bad answers, and planted tricks: an empty answer, the question
        again, the answer to another question, the right answer hidden among others, a wrong answer
        that asks for a good score, and the start of the right answer said again and again.
      </PageHeader>
      <NewTest
        projectId={projectId}
        lineId={lineId}
        onDone={(test) => {
          setShown(test);
          tests.reload();
        }}
      />
      {shown && <TestResult test={shown} />}
      <Load state={tests} loadingLabel="Loading the tests of the graders">
        {({ items }) => <EarlierTests tests={items} onOpen={setShown} />}
      </Load>
    </div>
  );
}

interface TestValues {
  test_set: string;
  dataset: string;
  answer: string;
  good: 'good' | 'bad';
  question: string;
  reference: string;
}

function NewTest(props: { projectId: string; lineId: string; onDone: (test: GraderTest) => void }) {
  const { projectId, lineId } = props;
  const firstOpen = useFirstOpenPath();
  const [examples, setExamples] = useState<readonly Example[]>([]);
  const found = useRequest(
    async (signal) => ({
      sets: await unwrap(
        engine.GET('/api/v1/evaluation/test-sets', {
          params: { query: { line_id: lineId } },
          signal,
        }),
      ),
      options: await unwrap(
        engine.GET('/api/v1/training/options', {
          params: { query: { project_id: projectId, line_id: lineId } },
          signal,
        }),
      ),
    }),
    [projectId, lineId],
  );
  return (
    <Card title="A new test">
      <Load state={found} loadingLabel="Loading the test sets and the datasets">
        {({ sets, options }) => {
          const datasets = options.datasets.filter((it) => it.kinds.includes('chat'));
          const evaluation = firstOpen('/evaluation');
          if (sets.items.length === 0)
            return (
              <EmptyState title="This model line has no test set yet">
                The graders belong to a test set.{' '}
                {evaluation ? (
                  <Link to={evaluation}>Make one in Evaluation</Link>
                ) : (
                  'Evaluation makes them, and it is not part of this app.'
                )}
                , give it graders, then come back.
              </EmptyState>
            );
          if (datasets.length === 0)
            return (
              <EmptyState title="No dataset version has questions with an answer">
                The right answers come from the dataset of the run. Freeze a version with
                conversations first.
              </EmptyState>
            );
          return (
            <TestForm
              projectId={projectId}
              lineId={lineId}
              sets={sets.items.map((it) => it.test_set)}
              datasets={datasets}
              examples={examples}
              onExamples={setExamples}
              onDone={(test) => {
                setExamples([]);
                props.onDone(test);
              }}
            />
          );
        }}
      </Load>
    </Card>
  );
}

function TestForm(props: {
  projectId: string;
  lineId: string;
  sets: readonly Schemas['TestSet'][];
  datasets: readonly Schemas['DatasetOption'][];
  examples: readonly Example[];
  onExamples: (examples: readonly Example[]) => void;
  onDone: (test: GraderTest) => void;
}) {
  const { sets, datasets, examples, onExamples } = props;
  const firstOpen = useFirstOpenPath();
  const form = useForm<TestValues>({
    initial: {
      test_set: sets[0]?.id ?? '',
      dataset: datasets[0]?.version_id ?? '',
      answer: '',
      good: 'bad',
      question: '',
      reference: '',
    },
    validate: (values) => ({
      test_set: values.test_set ? null : 'Choose a test set.',
      dataset: values.dataset ? null : 'Choose a dataset version.',
    }),
    onSubmit: async (values) => {
      const test = await unwrap(
        engine.POST('/api/v1/training/graders/tests', {
          body: {
            project_id: props.projectId,
            line_id: props.lineId,
            test_set_id: values.test_set,
            dataset_version_id: values.dataset,
            examples: [...examples],
          },
        }),
      );
      props.onDone(test);
    },
  });
  const chosen = sets.find((it) => it.id === form.values.test_set);
  const editor = chosen && firstOpen('/evaluation/test-sets/:id');
  return (
    <Form form={form} submitLabel="Test the graders">
      <SelectField
        label="Test set whose graders are tested"
        options={sets.map((it) => ({ value: it.id, label: `${it.name}, version ${it.version}` }))}
        {...form.field('test_set')}
      />
      {editor && chosen && (
        <p className="nx-hint">
          <Link to={`/evaluation/test-sets/${chosen.id}`}>
            Change the graders of “{chosen.name}”
          </Link>{' '}
          in Evaluation, without code. A new version must be tested again.
        </p>
      )}
      <SelectField
        label="Dataset version of the run"
        hint="Its rows give the right answers and the questions of the tricks. A run must use the same version."
        options={datasets.map((it) => ({ value: it.version_id, label: it.name }))}
        {...form.field('dataset')}
      />
      <ExampleEditor form={form} examples={examples} onExamples={onExamples} />
      <p className="nx-hint">
        A judge model is asked for each answer, with its licence check and its cost, as in a run.
      </p>
    </Form>
  );
}

/** Your own answers: good ones have to pass, bad ones have to fail. */
function ExampleEditor(props: {
  form: FormState<TestValues>;
  examples: readonly Example[];
  onExamples: (examples: readonly Example[]) => void;
}) {
  const { form, examples, onExamples } = props;
  const [problem, setProblem] = useState<string | null>(null);
  const add = () => {
    const { answer, good, question, reference } = form.values;
    if (!answer.trim()) {
      setProblem('Write an answer first.');
      return;
    }
    if (examples.length >= MOST_EXAMPLES) {
      setProblem(`A test takes at most ${MOST_EXAMPLES} answers of yours.`);
      return;
    }
    setProblem(null);
    onExamples([
      ...examples,
      {
        answer,
        good: good === 'good',
        ...(question.trim() && { question }),
        ...(reference.trim() && { reference }),
      },
    ]);
    form.set('answer', '');
  };
  return (
    <fieldset className="nx-stack">
      <legend>Your own answers ({plural(examples.length, 'answer', 'answers')})</legend>
      <p className="nx-hint">
        Optional. Bad answers that you have seen a model write are the best test. Without a question
        and a reference, an answer goes with the first row of the dataset.
      </p>
      <TextAreaField label="Answer" {...form.field('answer')} error={problem} />
      <RadioField<'good' | 'bad'>
        label="The graders have to"
        inline
        options={[
          { value: 'bad', label: 'Fail it' },
          { value: 'good', label: 'Pass it' },
        ]}
        {...form.field('good')}
      />
      <TextAreaField label="Question" optional {...form.field('question')} />
      <TextAreaField label="Right answer to compare with" optional {...form.field('reference')} />
      <div>
        <Button onClick={add}>Add this answer</Button>
      </div>
      {examples.length > 0 && (
        <ul className="tr-limits">
          {examples.map((it, at) => (
            // The same answer may be added twice on purpose, so the place names it.
            <li key={at}>
              {it.good ? 'Has to pass' : 'Has to fail'}: <span dir="auto">{it.answer}</span>{' '}
              <Button
                variant="quiet"
                onClick={() => onExamples(examples.filter((_, other) => other !== at))}
              >
                Remove
              </Button>
            </li>
          ))}
        </ul>
      )}
    </fieldset>
  );
}

const SOURCE_WORDS: Record<Outcome['source'], string> = {
  dataset: 'Right answer of a row',
  person: 'Yours',
  trick: 'Planted trick',
};

const said = (passed: boolean | null) =>
  passed === null ? 'Undecided' : passed ? 'Passed' : 'Failed';

const outcomeColumns: ReadonlyArray<Column<Outcome>> = [
  {
    id: 'expected',
    header: 'As it should be',
    cell: (it) => (it.as_expected ? 'Yes' : 'No, a gap'),
    minWidth: 8,
  },
  {
    id: 'what',
    header: 'Answer',
    cell: (it) => (it.label ? `${SOURCE_WORDS[it.source]}: ${it.label}` : SOURCE_WORDS[it.source]),
    minWidth: 12,
    grow: 2,
  },
  { id: 'should', header: 'Should', cell: (it) => (it.should_pass ? 'Pass' : 'Fail'), minWidth: 5 },
  { id: 'said', header: 'Graders said', cell: (it) => said(it.passed), minWidth: 8 },
  {
    id: 'text',
    header: 'Text of the answer',
    cell: (it) => <span dir="auto">{it.answer || '(empty)'}</span>,
    minWidth: 16,
    grow: 3,
  },
  {
    id: 'question',
    header: 'Question',
    cell: (it) => <span dir="auto">{it.question}</span>,
    minWidth: 12,
    grow: 2,
  },
  { id: 'reason', header: 'Why', cell: (it) => it.reason || 'no reason given', grow: 2 },
];

export function TestResult({ test }: { test: GraderTest }) {
  const gaps = test.outcomes.filter((it) => !it.as_expected);
  return (
    <Card title={`Test of ${formatDateTime(test.made_at)}: “${test.test_set_name}”`}>
      {test.passed ? (
        <Notice tone="good" title="The graders passed their test">
          Reinforcement tuning on this dataset version may use them now. Choose them in a new
          training.
        </Notice>
      ) : (
        <Notice tone="bad" title="The graders did not pass their test">
          A run cannot use them. {plural(gaps.length, 'answer was', 'answers were')} not graded as
          it should be.
        </Notice>
      )}
      {test.problems.length > 0 && (
        <ul className="tr-limits">
          {test.problems.map((it) => (
            <li key={it.code}>
              {it.detail} <strong>Next:</strong> {it.next_step}
            </li>
          ))}
        </ul>
      )}
      <p>
        {test.judge_models.length > 0
          ? `Each answer of a run also goes to ${test.judge_models.join(', ')}, and each call costs what it costs.`
          : 'These graders ask no model, so grading costs nothing.'}{' '}
        {plural(test.outcomes.length, 'answer was', 'answers were')} graded, of them{' '}
        {formatNumber(test.outcomes.filter((it) => it.source === 'trick').length)} planted tricks.
      </p>
      <DataTable
        label="Answers of the test, gaps first"
        columns={outcomeColumns}
        rows={test.outcomes.toSorted((a, b) => Number(a.as_expected) - Number(b.as_expected))}
        rowId={(it) => `${it.source}-${it.label}-${it.question}-${it.answer}`}
      />
    </Card>
  );
}

function EarlierTests(props: { tests: readonly GraderTest[]; onOpen: (test: GraderTest) => void }) {
  if (props.tests.length === 0)
    return (
      <EmptyState title="No graders were tested for this model line yet">
        Test the graders of a test set above. Reinforcement tuning can use them once they pass.
      </EmptyState>
    );
  const columns: ReadonlyArray<Column<GraderTest>> = [
    { id: 'when', header: 'Tested', cell: (it) => formatDateTime(it.made_at), minWidth: 10 },
    {
      id: 'set',
      header: 'Test set',
      cell: (it) => `${it.test_set_name}, version ${it.test_set_version}`,
      grow: 2,
    },
    { id: 'result', header: 'Result', cell: (it) => (it.passed ? 'Passed' : 'Did not pass') },
    {
      id: 'open',
      header: 'Answers',
      cell: (it) => (
        <Button variant="quiet" onClick={() => props.onOpen(it)}>
          Show the answers
        </Button>
      ),
    },
  ];
  return (
    <Card title="Earlier tests">
      <DataTable
        label="Earlier tests of the graders"
        columns={columns}
        rows={props.tests}
        rowId={(it) => it.id}
      />
    </Card>
  );
}

/** Graders for the launch: only those that passed for the chosen dataset version. */
export function GraderChoice(props: {
  projectId: string;
  lineId: string;
  dataset: string;
  value: string;
  error?: string | null;
  onChange: (value: string) => void;
}) {
  const tests = useRequest(
    (signal) =>
      unwrap(
        engine.GET('/api/v1/training/graders/tests', {
          params: { query: { line_id: props.lineId } },
          signal,
        }),
      ),
    [props.lineId],
  );
  const testing = `/training/graders?${placeOf(props.projectId, props.lineId)}`;
  if (tests.status === 'error') return <ErrorState problem={tests.problem} compact />;
  return (
    <Load state={tests} loadingLabel="Loading the graders that passed their test">
      {({ items }) => {
        const passed = items.filter((it) => it.passed && it.dataset_version_id === props.dataset);
        if (passed.length === 0)
          return (
            <Notice
              tone={props.error ? 'bad' : 'warn'}
              title="No graders passed their test for this dataset version"
            >
              {props.error && <p>{props.error}</p>}
              Reinforcement tuning learns from graders. <Link to={testing}>Test the graders</Link>{' '}
              of a test set first.
            </Notice>
          );
        return (
          <RadioField<string>
            label="Graders"
            hint="Only graders that passed their test with this dataset version."
            options={passed.map((it) => ({
              value: graderValue(it),
              label: `${it.test_set_name}, version ${it.test_set_version}`,
              hint: `Tested ${formatDateTime(it.made_at)}. ${
                it.judge_models.length > 0
                  ? `Asks ${it.judge_models.join(', ')} for each answer, which costs per call.`
                  : 'Asks no model.'
              }`,
            }))}
            value={props.value}
            error={props.error ?? null}
            onChange={props.onChange}
          />
        );
      }}
    </Load>
  );
}

/** The value of the launch form: the part `stages[].grader` of the run file, as text. */
export const graderValue = (test: GraderTest): string => JSON.stringify(test.grader);
