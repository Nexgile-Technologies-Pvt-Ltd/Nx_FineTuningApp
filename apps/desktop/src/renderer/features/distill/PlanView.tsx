/** What would happen: what stands in the way, and one estimate for the teacher and the training. */
import {
  Button,
  CodeView,
  type Column,
  DataTable,
  Dialog,
  Form,
  formatBytes,
  formatMoney,
  formatNumber,
  KeyValueList,
  Notice,
  plural,
  Refusal,
  SampleDataNotice,
  StatusLabel,
  TextField,
  useForm,
} from '@nexgile/ui';
import { useState } from 'react';
import { Link } from 'react-router';
import { useFirstOpenPath } from '../../app/open-paths';
import { big, type Cost, type Estimate, type Plan } from './data';
import { TeachersOfPlan } from './TeachersTable';
import { NO_ORDINARY } from './values';
import { aboutModel, costRange, promptsInWords, timeRange, toLoad, whereItRuns } from './words';

type Problem = Plan['problems'][number];

export interface PlanChange {
  method?: 'written_answers';
  teacher?: string;
  sample?: string;
  budget?: string;
  ordinary?: string;
  acceptPart?: boolean;
  overrideReason?: string;
}

export function PlanView(props: {
  plan: Plan;
  /** The student writes, and the teacher scores each word. */
  scores: boolean;
  /** The student of an earlier distillation goes on. */
  isRepair: boolean;
  busy: boolean;
  /** The form has changed since, so these numbers belong to older choices. */
  outdated: boolean;
  overrideReason: string | undefined;
  onChange: (change: PlanChange) => void;
}) {
  const { plan, onChange } = props;
  const [open, setOpen] = useState<'file' | 'override' | null>(null);
  const several = plan.teachers.length > 1;
  const teacher = several ? 'several teachers' : plan.teacher.name;
  return (
    <div className="nx-stack" aria-busy={props.busy || undefined}>
      {plan.sample && (
        <SampleDataNotice>
          The models are made up. The result is no more than a test of the path.
        </SampleDataNotice>
      )}
      {props.outdated && (
        <Notice tone="warn" title="This plan belongs to your choices from before">
          Show the new plan to see the numbers for the choices you have now.
        </Notice>
      )}
      <p>
        {props.scores ? (
          <>
            On {plan.target_name}, <strong>{plan.student.name}</strong> answers{' '}
            {promptsInWords(plan.estimate.teacher.prompts)}, and{' '}
            {several ? (
              <>
                each word is scored by one of <strong>{teacher}</strong>.
              </>
            ) : (
              <>
                <strong>{teacher}</strong> scores each word.
              </>
            )}
          </>
        ) : (
          <>
            <strong>{plan.student.name}</strong> learns from <strong>{teacher}</strong> on{' '}
            {plan.target_name}, with {promptsInWords(plan.estimate.teacher.prompts)}.
          </>
        )}{' '}
        {plan.test_set_name !== null &&
          (props.isRepair
            ? `At the end it answers the test set “${plan.test_set_name}” and the test of general skills again.`
            : `First, ${several ? 'all' : 'both'} of them answer the test set “${plan.test_set_name}”.`)}
      </p>
      {several && <TeachersOfPlan plan={plan} scores={props.scores} />}
      {plan.experts && (
        <p>
          It also learns from {plural(plan.experts.rows, 'row', 'rows')} of{' '}
          {props.isRepair ? 'its task' : 'experts'} in “{plan.experts.name}”
          {plan.experts.weight > 1 && `, and each of them counts ${plan.experts.weight} times`}.
          {plan.experts.most_characters !== null &&
            ` Answers of the teacher with more than ${formatNumber(plan.experts.most_characters)} characters are left out.`}
        </p>
      )}
      {plan.ordinary && (
        <p>
          To compare, the same model is trained without a teacher too, on{' '}
          {plural(plan.ordinary.rows, 'answer', 'answers')} that people wrote in “
          {plan.ordinary.name}”.
        </p>
      )}
      {plan.can_start && plan.ordinary === null && !props.isRepair && (
        <Notice tone="info" title="There is no ordinary fine-tune to compare with">
          {plan.why_no_ordinary} You will not see whether the same is possible without a teacher.
        </Notice>
      )}
      {plan.problems.map((problem) => (
        <Stop
          key={`${problem.code} ${problem.detail}`}
          problem={problem}
          plan={plan}
          scores={props.scores}
          isRepair={props.isRepair}
          onChange={onChange}
          onOverride={() => setOpen('override')}
        />
      ))}
      {plan.can_start && props.overrideReason && (
        <StatusLabel tone="warn">Starts in spite of the estimate</StatusLabel>
      )}
      {plan.warnings.map((warning) => (
        <Notice key={warning} tone="warn">
          {warning}
        </Notice>
      ))}
      <EstimateView estimate={plan.estimate} scores={props.scores} />
      <div>
        <Button size="small" variant="quiet" icon="document" onClick={() => setOpen('file')}>
          Show the run file
        </Button>
      </div>
      <Dialog
        open={open === 'file'}
        title="Run file of this distillation"
        size="large"
        onClose={() => setOpen(null)}
      >
        <CodeView label="Run file" text={plan.run_file} />
      </Dialog>
      <Dialog
        open={open === 'override'}
        title="Start it anyway?"
        size="small"
        onClose={() => setOpen(null)}
      >
        <OverrideForm
          onCancel={() => setOpen(null)}
          onSaved={(overrideReason) => {
            setOpen(null);
            onChange({ overrideReason });
          }}
        />
      </Dialog>
    </div>
  );
}

/** One thing that stands in the way, with every way out that the app can take by itself. */
function Stop(props: {
  problem: Problem;
  plan: Plan;
  scores: boolean;
  isRepair: boolean;
  onChange: (change: PlanChange) => void;
  onOverride: () => void;
}) {
  const { problem, plan, onChange } = props;
  const connections = useFirstOpenPath()('/catalogue/connections');
  const { budget } = plan.estimate;
  // Only the model from before any tuning can bring back what it could do.
  // With several teachers the table in the form says which one is meant.
  const aboutTeacher =
    !props.isRepair &&
    plan.teachers.length === 0 &&
    (problem.code.startsWith('distill.teacher_') ||
      ABOUT_THE_PAIR.has(problem.code) ||
      plan.teacher.blocked_reason === problem.detail);
  const aboutBudget = problem.code.startsWith('distill.budget_');
  const aboutOrdinary = problem.code.startsWith('distill.ordinary_');
  const goesAwayWithAnswers =
    ABOUT_THE_PAIR.has(problem.code) ||
    problem.code.startsWith('distill.on_policy_') ||
    problem.code === 'compute.does_not_fit';
  const actions = [
    plan.can_write_answers && goesAwayWithAnswers && (
      <Button key="write" size="small" onClick={() => onChange({ method: 'written_answers' })}>
        Learn from written answers
      </Button>
    ),
    aboutOrdinary && (
      <Button key="no-ordinary" size="small" onClick={() => onChange({ ordinary: NO_ORDINARY })}>
        Do without the ordinary fine-tune
      </Button>
    ),
    aboutBudget && budget.covers_prompts !== null && budget.covers_prompts > 0 && (
      <Button
        key="sample"
        size="small"
        onClick={() => onChange({ sample: String(budget.covers_prompts) })}
      >
        Use a sample of {formatNumber(budget.covers_prompts)}
      </Button>
    ),
    aboutBudget && budget.needed !== null && (
      <Button key="budget" size="small" onClick={() => onChange({ budget: budget.needed ?? '' })}>
        Raise the budget to {formatMoney(Number(budget.needed) * 1e6, budget.currency)}
      </Button>
    ),
    aboutBudget && plan.ordinary !== null && (
      <Button key="no-ordinary" size="small" onClick={() => onChange({ ordinary: NO_ORDINARY })}>
        Do without the ordinary fine-tune
      </Button>
    ),
    aboutBudget && plan.can_accept_part && (
      <Button key="part" size="small" onClick={() => onChange({ acceptPart: true })}>
        Start, and ask me when it is used up
      </Button>
    ),
    problem.code === 'compute.does_not_fit' && plan.can_override && (
      <Button key="override" size="small" onClick={props.onOverride}>
        Start it anyway
      </Button>
    ),
  ].filter(Boolean);
  return (
    <>
      <Refusal
        title="This distillation cannot start yet"
        rule={RULES[Object.keys(RULES).find((it) => problem.code.startsWith(it)) ?? ''] ?? RULE}
        because={problem.detail}
        nextStep={problem.next_step}
        action={actions.length > 0 ? <div className="ds-actions">{actions}</div> : undefined}
      />
      {aboutTeacher && (
        <section aria-label="Other teachers" className="nx-stack">
          <h3>
            {props.scores ? 'Teachers that can score now' : 'Teachers that you can use instead'}
          </h3>
          {plan.alternatives.length === 0 && (
            <p>
              {props.scores
                ? 'No other model that may be a teacher is here, runs here and has the words of the student.'
                : 'No other model that may be a teacher runs here or has a connection.'}
            </p>
          )}
          <ul className="ds-prompts">
            {plan.alternatives.map((model) => (
              <li key={model.id}>
                <div className="ds-actions">
                  <strong>{model.name}</strong>
                  {whereItRuns(model)}
                  <Button size="small" onClick={() => onChange({ teacher: model.id })}>
                    Use {model.name}
                  </Button>
                </div>
                <div className="nx-hint ds-model-facts">
                  {aboutModel(model)}
                  {toLoad(model)}
                </div>
              </li>
            ))}
          </ul>
          {connections && !props.scores && (
            <Link to={connections}>Add a GPU server or a hosted model as a connection</Link>
          )}
        </section>
      )}
    </>
  );
}

/** The two models do not fit each other. Another teacher can, and written answers always do. */
const ABOUT_THE_PAIR: ReadonlySet<string> = new Set([
  'distill.no_token_scores',
  'distill.other_vocabulary',
  'distill.vocabulary_unknown',
]);

const RULE = 'Everything that a distillation needs has to be ready before it starts.';
const RULES: Record<string, string> = {
  'catalogue.model_not_on_this_computer':
    'The files of both models have to be here before the student can be trained.',
  'catalogue.': 'The licence gate decides which model may be a teacher or a student.',
  'distill.no_token_scores':
    'A teacher can score the words of a student only when the app itself runs it.',
  'distill.other_vocabulary':
    'A teacher can score the words of a student only when both split a text in the same way.',
  'distill.vocabulary_unknown':
    'A teacher can score the words of a student only when both split a text in the same way.',
  'distill.on_policy_': 'The teacher and the student work on the same GPU at the same time.',
  'distill.budget_':
    'The app never spends more than your budget, for the teacher and the training.',
  'distill.ordinary_':
    'The ordinary fine-tune learns from answers of people only, and never from test cases.',
  'distill.repair_':
    'A repair goes on from the student as it is, with the model from before any tuning as teacher.',
  'distill.price_': 'The app never spends more than your budget, for the teacher and the training.',
  'compute.does_not_fit': 'A run starts only when the estimate says that it fits into the memory.',
  'fit.': 'The fit check has to say that training is worth it, or a person has to overrule it.',
};

interface Row {
  id: string;
  part: string;
  what: string;
  time: string;
  cost: Cost;
  /** Its cost is a part of another row. */
  isInside?: boolean;
  /** Nobody knows how many hours it needs, only what an hour costs. */
  byTheHour?: boolean;
}

const columns: ReadonlyArray<Column<Row>> = [
  { id: 'part', header: 'Part', cell: (row) => row.part, minWidth: 8 },
  {
    id: 'what',
    header: 'What it does',
    cell: (row) => (
      <>
        {row.what}
        <div className="nx-hint">{row.cost.basis}</div>
      </>
    ),
    minWidth: 14,
    grow: 3,
  },
  { id: 'time', header: 'Time', cell: (row) => row.time, minWidth: 8 },
  {
    id: 'cost',
    header: 'Cost',
    cell: (row) =>
      row.isInside ? 'in the training' : row.byTheHour ? 'by the hour' : costRange(row.cost),
    align: 'end',
    minWidth: 9,
  },
];

/** "400 rows, 9 GB of 22 GB of memory". */
function rowsAndMemory(training: Estimate['training']): string {
  const memory = big(training.memory_bytes);
  const limit = big(training.memory_limit_bytes);
  return [
    plural(training.rows, 'row', 'rows'),
    ...(memory === null
      ? []
      : [`${formatBytes(memory)}${limit === null ? '' : ` of ${formatBytes(limit)}`} of memory`]),
  ].join(', ');
}

export function EstimateView({ estimate, scores }: { estimate: Estimate; scores: boolean }) {
  const { test, teacher, training, ordinary, total, budget } = estimate;
  return (
    <>
      <DataTable
        label="Estimate"
        layout="fit"
        columns={columns}
        rowId={(row) => row.id}
        rows={[
          ...(test
            ? [
                {
                  id: 'test',
                  part: 'Test of the teacher',
                  what: `Answers ${plural(test.cases, 'case', 'cases')} of the test set, before anything else. Your budget does not pay for it`,
                  time: 'not known yet',
                  cost: test.cost,
                  byTheHour: test.by_the_hour,
                },
              ]
            : []),
          {
            id: 'teacher',
            part: 'Teacher',
            what: scores
              ? 'Scores each word that the student writes'
              : `${formatNumber(teacher.answers)} answers to ${promptsInWords(teacher.prompts)}, ${formatNumber(big(teacher.input_tokens))} tokens to read and up to ${formatNumber(big(teacher.high_output_tokens))} to write`,
            time: scores ? 'in the training' : 'not known yet',
            cost: teacher.cost,
            byTheHour: teacher.by_the_hour,
            isInside: scores,
          },
          {
            id: 'training',
            part: 'Training',
            what: `Up to ${rowsAndMemory(training)}`,
            time: timeRange(training.low_seconds, training.high_seconds),
            cost: training.cost,
          },
          ...(ordinary
            ? [
                {
                  id: 'ordinary',
                  part: 'Ordinary fine-tune',
                  what: rowsAndMemory(ordinary),
                  time: timeRange(ordinary.low_seconds, ordinary.high_seconds),
                  cost: ordinary.cost,
                },
              ]
            : []),
          {
            id: 'total',
            part: 'Together',
            what: 'The whole distillation',
            time: '',
            cost: total,
          },
        ]}
      />
      <KeyValueList
        items={[
          {
            label: 'Your budget',
            value: formatMoney(Number(budget.amount_micros), budget.currency),
          },
          {
            label: 'It covers',
            value: `${whatItCovers(estimate)}${test ? '. The test is not part of it' : ''}`,
          },
        ]}
      />
    </>
  );
}

function whatItCovers({ teacher, ordinary, budget }: Estimate): string {
  const trainings = ordinary ? 'both trainings' : 'the training';
  if (teacher.by_the_hour)
    return `${trainings}, and as many hours of the teacher as the rest pays for`;
  if (budget.covers_all === null) return 'not known, because a price is missing';
  return budget.covers_all
    ? 'everything, even when all answers are as long as you allow'
    : `${promptsInWords(budget.covers_prompts ?? 0)} and ${trainings}, when all answers are as long as you allow`;
}

function OverrideForm(props: { onSaved: (reason: string) => void; onCancel: () => void }) {
  const form = useForm({
    initial: { reason: '' },
    validate: ({ reason }) => ({
      reason: reason.trim().length < 3 ? 'Say why, in a few words.' : null,
    }),
    onSubmit: ({ reason }) => props.onSaved(reason.trim()),
  });
  return (
    <Form form={form} submitLabel="Add to the plan" onCancel={props.onCancel}>
      <p>
        The estimate says that the training needs more memory than there is. It will probably stop
        with “out of memory”, after the teacher was paid. Your reason goes into the activity log.
      </p>
      <TextField label="Reason" maxLength={300} {...form.field('reason')} />
    </Form>
  );
}
