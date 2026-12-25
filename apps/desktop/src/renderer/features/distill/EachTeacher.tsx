/** What each of several teachers did in each of its categories, and what it cost (DST-13). */
import {
  Card,
  type Column,
  DataTable,
  formatMoney,
  formatNumber,
  plural,
  StatusLabel,
} from '@nexgile/ui';
import { big, type Run, type TeacherReport } from './data';
import { passed } from './reportChart';
import { partInWords } from './words';

type Result = TeacherReport['categories'][number];
type Score = Result['teacher'];

const score = (it: Score) => (it === null ? 'no test case' : passed(it));

function cost(it: Result, scores: boolean): string {
  if (scores) return 'in the training';
  if (it.answers === 0) return 'nothing';
  if (it.cost_micros === null) return 'not known';
  // An answer of a model on this computer costs nothing, and has no currency.
  if (it.currency === null) return 'nothing';
  return formatMoney(Number(it.cost_micros), it.currency);
}

const columnsOf = (scores: boolean): ReadonlyArray<Column<Result>> => [
  {
    id: 'category',
    header: 'Category',
    minWidth: 10,
    grow: 2,
    cell: (it) => it.category ?? 'Without a category',
  },
  { id: 'teacher', header: 'Teacher passed', minWidth: 9, cell: (it) => score(it.teacher) },
  { id: 'untuned', header: 'Untuned student', minWidth: 9, cell: (it) => score(it.untuned) },
  {
    id: 'student',
    header: 'Distilled student',
    minWidth: 9,
    cell: (it) =>
      it.student === null && it.untuned !== null ? 'not tested yet' : score(it.student),
  },
  scores
    ? {
        id: 'prompts',
        header: 'Questions',
        align: 'end',
        minWidth: 6,
        cell: (it) => formatNumber(it.prompts),
      }
    : {
        id: 'kept',
        header: 'Answers kept',
        align: 'end',
        minWidth: 7,
        cell: (it) => `${formatNumber(it.kept)} of ${formatNumber(it.answers)}`,
      },
  {
    id: 'cost',
    header: 'Cost of its answers',
    align: 'end',
    minWidth: 8,
    cell: (it) => (
      <>
        {cost(it, scores)}
        {!scores && it.answers > 0 && (
          <div className="nx-hint">
            {formatNumber(big(it.input_tokens))} tokens read, {formatNumber(big(it.output_tokens))}{' '}
            written
          </div>
        )}
      </>
    ),
  },
];

function testCost({ test }: TeacherReport): string {
  if (test.entries === 0) return 'What its test cost is not known.';
  const amounts = test.amounts.map((it) => formatMoney(Number(it.micros), it.currency));
  if (amounts.length > 0) return `Its test cost ${amounts.join(' and ')}.`;
  return test.open_entries > 0 ? 'What its test cost has no price yet.' : 'Its test cost nothing.';
}

export function EachTeacher(props: { run: Run; teachers: readonly TeacherReport[] }) {
  const { run, teachers } = props;
  // They wrote nothing, and scored each word of the student.
  const scores = run.method === 'on_policy';
  if (teachers.length === 0) return null;
  const partOf = (it: TeacherReport) =>
    partInWords(run.teachers.find((one) => one.id === it.model_id) ?? { ...it, categories: [] });
  return (
    <Card title={`${plural(teachers.length, 'teacher', 'teachers')}, one by one`}>
      <div className="nx-stack">
        {teachers.map((it) => (
          <section key={it.model_id} aria-label={it.name} className="nx-stack">
            <h3>{it.name}</h3>
            <p>
              For {partOf(it)}. {it.left_out === null && testCost(it)}
            </p>
            {it.left_out !== null && (
              <p>
                <StatusLabel tone="warn">Locked, so it did nothing</StatusLabel> {it.left_out}
              </p>
            )}
            {it.categories.length > 0 && (
              <DataTable
                label={`Categories of ${it.name}`}
                layout="fit"
                columns={columnsOf(scores)}
                rows={it.categories}
                rowId={(one) => one.category ?? ''}
              />
            )}
          </section>
        ))}
        <p className="nx-hint">
          {scores
            ? 'The teachers scored during the training. What that took is in the GPU time of the training.'
            : 'A GPU that is paid by the hour has no price for one category. Its hours are in the cost of all teachers together.'}
        </p>
      </div>
    </Card>
  );
}
