/** Choose a teacher, a student, prompts and a budget, see what would happen, and confirm once. */
import { unwrap } from '@nexgile/api-client';
import {
  Button,
  Card,
  CheckboxField,
  Dialog,
  EmptyState,
  ErrorState,
  Form,
  formatNumber,
  Icon,
  Load,
  Notice,
  NumberField,
  PageHeader,
  plural,
  RadioField,
  Refusal,
  SelectField,
  TextField,
  useForm,
  useRequest,
} from '@nexgile/ui';
import { useEffect, useRef, useState } from 'react';
import { Link, useNavigate } from 'react-router';
import { engine } from '../../app/engine';
import type { ScreenProps } from '../../app/feature';
import { useFirstOpenPath } from '../../app/open-paths';
import { AddPrompts } from './AddPrompts';
import {
  type Choices,
  type Options,
  type Plan,
  placeOf,
  type PromptSet,
  type RepairOffer,
  useAction,
} from './data';
import { CategoryTeachers } from './CategoryTeachers';
import { ModelPicker } from './ModelPicker';
import { type PlanChange, PlanView } from './PlanView';
import { PromptsView } from './PromptsView';
import {
  type Answers,
  type Bits,
  canScore,
  type Divergence,
  type Method,
  NO_ORDINARY,
  problemsOf,
  repairValues,
  startValues,
  SUGGESTED,
  toChoices,
  type Values,
} from './values';
import { WithLine } from './WithLine';
import { leftOutWords, promptsInWords } from './words';
import './distill.css';

export function StartScreen(props: ScreenProps) {
  const repairs = props.query.get('repairs');
  if (repairs) return <Repair key={repairs} screen={props} runId={repairs} />;
  return (
    <WithLine path="/distill/new" screen={props}>
      {(projectId, lineId) => (
        // A form that was filled in for one line must not stay for another.
        <StartOfLine key={lineId} projectId={projectId} lineId={lineId} />
      )}
    </WithLine>
  );
}

function StartOfLine({ projectId, lineId }: { projectId: string; lineId: string }) {
  const options = useRequest(
    (signal) =>
      unwrap(
        engine.GET('/api/v1/distill/options', {
          params: { query: { project_id: projectId, line_id: lineId } },
          signal,
        }),
      ),
    [projectId, lineId],
  );
  return (
    <div className="nx-stack">
      <PageHeader
        title="New training"
        trail={<Link to={`/distill?${placeOf(projectId, lineId)}`}>Distillation</Link>}
      >
        Nothing starts, and nothing is paid for, before you have seen the plan and confirmed it.
      </PageHeader>
      <Ways place={placeOf(projectId, lineId)} />
      <Load
        state={options}
        loadingLabel="Loading models and prompts"
        isEmpty={(data) => data.teachers.length === 0 || data.students.length === 0}
        whenEmpty={
          <EmptyState title="A distillation needs a teacher and a student">
            The catalogue has no chat model that this project may see. Add one there, then come
            back.
          </EmptyState>
        }
      >
        {(data) => <Start options={data} projectId={projectId} lineId={lineId} />}
      </Load>
    </div>
  );
}

/** The student of an earlier distillation goes on, and wins back general skills (DST-12). */
function Repair({ screen, runId }: { screen: ScreenProps; runId: string }) {
  const found = useRequest(
    async (signal) => {
      const params = { path: { run_id: runId } };
      const [run, offer] = await Promise.all([
        unwrap(engine.GET('/api/v1/distill/runs/{run_id}', { params, signal })),
        unwrap(engine.GET('/api/v1/distill/runs/{run_id}/repair', { params, signal })),
      ]);
      const query = { project_id: run.project_id, line_id: run.line_id };
      const options = await unwrap(
        engine.GET('/api/v1/distill/options', { params: { query }, signal }),
      );
      return { run, offer, options };
    },
    [runId],
  );
  const { projectId } = screen;
  return (
    <Load state={found} loadingLabel="Loading the distillation">
      {({ run, offer, options }) => (
        <div className="nx-stack">
          <PageHeader
            title="Win back general skills"
            trail={<Link to={`/distill/runs/${run.id}`}>{run.name}</Link>}
          >
            The student learned one task and forgot something else. In a repair it goes on from
            where it is: the model from before any tuning answers general prompts, and the student
            learns from them and from the rows of its task again.
          </PageHeader>
          {offer.problem ? (
            <Refusal
              title="This student cannot be repaired"
              rule="A repair goes on from a student that is still there and that was tested in general skills."
              because={offer.problem.detail}
              nextStep={offer.problem.next_step}
            />
          ) : (
            <Start
              options={options}
              projectId={projectId ?? run.project_id}
              lineId={run.line_id}
              repair={offer}
            />
          )}
        </div>
      )}
    </Load>
  );
}

/** Both ways to a small model begin on the same screen (TRN-15). */
function Ways({ place }: { place: string }) {
  const training = useFirstOpenPath()('/training/new');
  if (training === null) return null;
  return (
    <nav aria-label="What the model learns from">
      <ul className="ds-ways">
        <li>
          <Link className="ds-way" to={`${training}?${place}`}>
            <strong>Tune on my answers</strong>
            <span className="nx-hint">You have a dataset with questions and good answers.</span>
          </Link>
        </li>
        <li>
          <Link className="ds-way" to={`/distill/new?${place}`} aria-current="page">
            <strong>
              <Icon name="check" /> Learn from a teacher
            </strong>
            <span className="nx-hint">
              You have questions only. A larger model writes the answers, or scores them.
            </span>
          </Link>
        </li>
      </ul>
    </nav>
  );
}

function Start(props: {
  options: Options;
  projectId: string;
  lineId: string;
  repair?: RepairOffer;
}) {
  const { options, projectId, lineId, repair } = props;
  const navigate = useNavigate();
  const [sets, setSets] = useState<readonly PromptSet[]>(options.prompt_sets);
  const [answers, setAnswers] = useState<Answers>({});
  const [open, setOpen] = useState<'add' | 'look' | null>(null);
  const [planned, setPlanned] = useState<{ choices: Choices; plan: Plan } | null>(null);
  const result = useRef<HTMLHeadingElement>(null);
  const start = useAction();
  const general = useAction();
  /** Answers for the next plan only. A change in the form asks the questions again. */
  const nextAnswers = useRef<Answers>({});
  const [round, setRound] = useState(0);

  const choicesOf = (values: Values, given = answers) =>
    toChoices(values, given, options, {
      projectId,
      lineId,
      set: sets.find((it) => it.id === values.prompts),
      ...(repair && { repairs: repair.first_run_id }),
    });

  const form = useForm<Values>({
    initial: repair ? repairValues(options, repair) : startValues(options),
    validate: (values) => problemsOf(values, sets),
    onSubmit: async (values) => {
      const given = nextAnswers.current;
      nextAnswers.current = {};
      setAnswers(given);
      const choices = choicesOf(values, given);
      const plan = await unwrap(engine.POST('/api/v1/distill/plan', { body: choices }));
      setPlanned({ choices, plan });
    },
  });
  const { values } = form;
  const scores = values.method === 'on_policy';
  const teachers = scores ? options.teachers.filter(canScore) : options.teachers;
  const set = sets.find((it) => it.id === values.prompts);

  const use = (added: PromptSet) => {
    setSets((old) => [added, ...old.filter((it) => it.id !== added.id)]);
    form.set('prompts', added.id);
  };

  /** A way out that the plan offers gives a new plan at once. */
  const change = ({ acceptPart, overrideReason, ...fields }: PlanChange) => {
    for (const [name, value] of Object.entries(fields))
      form.set(name as keyof typeof fields, value);
    nextAnswers.current = {
      ...answers,
      ...(acceptPart !== undefined && { acceptPart }),
      ...(overrideReason !== undefined && { overrideReason }),
    };
    setRound((old) => old + 1);
  };
  // The form knows the new values only after it was drawn again.
  const submit = useRef(form.submit);
  submit.current = form.submit;
  useEffect(() => {
    if (round > 0) void submit.current();
  }, [round]);
  // The plan stands below the form, so the focus goes there.
  useEffect(() => {
    if (planned) result.current?.focus();
  }, [planned]);

  // The estimate and the money belong to the choices that were sent, and to no others.
  const wrong = Object.keys(problemsOf(values, sets)).length > 0;
  const outdated =
    planned !== null &&
    (wrong || JSON.stringify(choicesOf(values)) !== JSON.stringify(planned.choices));

  return (
    <>
      <Card title={repair ? 'Repair' : 'Learn from a teacher'}>
        <Form form={form} submitLabel={planned ? 'Show the new plan' : 'Show the plan'}>
          <TextField label="Name" maxLength={100} {...form.field('name')} />
          {repair && <WhoTakesPart repair={repair} />}
          {!repair && options.can_be_on_policy && (
            <RadioField<Method>
              label="What the teacher does"
              options={[
                {
                  value: 'written_answers',
                  label: 'It writes the answers',
                  hint: 'The student learns from its texts. Any teacher can do it whose terms allow it, a hosted model too.',
                },
                {
                  value: 'on_policy',
                  label: 'It scores the answers of the student (on-policy)',
                  hint: 'The student writes, and the teacher says for each word how likely it finds it. This corrects the mistakes that the student really makes. It needs an open teacher that splits a text into the same words as the student, and a GPU that holds both at the same time.',
                },
              ]}
              value={values.method}
              onChange={(method) => {
                form.set('method', method);
                const teacher = options.teachers.find((it) => it.id === values.teacher);
                if (method === 'written_answers') return;
                if (teacher && !canScore(teacher)) form.set('teacher', '');
                form.set(
                  'category_teachers',
                  Object.fromEntries(
                    Object.entries(values.category_teachers).filter(([, id]) =>
                      options.teachers.some((it) => it.id === id && canScore(it)),
                    ),
                  ),
                );
              }}
            />
          )}
          {!repair && (
            <>
              <ModelPicker
                label="Teacher"
                hint={
                  scores
                    ? 'The larger model that scores the answers. Its licence has to allow it. Hosted models are not listed, because their services give no scores for a text of another model.'
                    : 'The larger model that writes the answers. Its licence has to allow it.'
                }
                models={teachers}
                {...form.field('teacher')}
              />
              <ModelPicker
                label="Student"
                hint={`The smaller model that ${scores ? 'writes and learns' : 'learns from these answers'}. “Runs here” is about using it later, not about the training.`}
                models={options.students}
                {...form.field('student')}
              />
            </>
          )}
          <SelectField
            label="Prompts"
            hint={
              set
                ? `${promptsInWords(set.count)}. ${leftOutWords(set)}`
                : repair
                  ? 'Questions about everything but the task, such as the ones that come with the app.'
                  : 'Questions such as those that the model will get. No answers are needed.'
            }
            placeholder="Choose a set of prompts"
            options={sets.map((it) => ({
              value: it.id,
              label: `${it.name}, ${promptsInWords(it.count)}`,
            }))}
            {...form.field('prompts')}
          />
          <div className="ds-actions">
            {repair && !sets.some((it) => it.source === 'general') && (
              <Button
                size="small"
                icon="add"
                busy={general.busy}
                onClick={() =>
                  void general.run(async () =>
                    use(
                      await unwrap(
                        engine.POST('/api/v1/distill/prompt-sets/general', {
                          body: { line_id: lineId },
                        }),
                      ),
                    ),
                  )
                }
              >
                Use the general prompts of the app
              </Button>
            )}
            <Button size="small" icon="add" onClick={() => setOpen('add')}>
              Add prompts
            </Button>
            {set && (
              <Button size="small" variant="quiet" onClick={() => setOpen('look')}>
                Look at the prompts
              </Button>
            )}
          </div>
          {general.problem && <ErrorState problem={general.problem} compact />}
          {!repair && set && (
            <CategoryTeachers
              set={set}
              models={teachers}
              forTheRest={values.teacher}
              {...form.field('category_teachers')}
            />
          )}
          {repair && (
            <SelectField
              label="Rows of its task"
              hint="The student sees them again, so that it does not forget its task. The dataset that it learned from is chosen."
              options={[{ value: '', label: 'None' }, ...taskRows(options, repair)]}
              {...form.field('experts')}
            />
          )}
          {!scores && !repair && (
            <SelectField
              label="Rows of experts"
              optional
              hint="A dataset version with answers that people wrote or accepted. The student learns from them too, and they win over the teacher."
              options={[
                { value: '', label: 'None' },
                ...options.datasets.map((it) => ({
                  value: it.version_id,
                  label: `${it.name}, ${formatNumber(it.rows)} rows`,
                })),
              ]}
              {...form.field('experts')}
            />
          )}
          {!scores && !repair && values.experts !== '' && (
            <>
              <CheckboxField
                label="Experts wrote every row of it"
                hint="Without this, only rows count that somebody wrote, edited or accepted in the app."
                {...form.check('every_expert_row')}
              />
              <div className="ds-settings">
                <NumberField
                  label="Weight of an expert row"
                  hint="From 1 to 20. With 3, each of them counts as much as three answers of the teacher."
                  {...form.field('expert_weight')}
                />
                <NumberField
                  label="Longest answer against the experts"
                  unit="times"
                  optional
                  hint="An answer that is so many times as long as a long expert row is left out. Empty means no limit."
                  {...form.field('longer_than_experts')}
                />
              </div>
            </>
          )}
          {!repair && (
            <>
              <SelectField
                label="Compare with an ordinary fine-tune"
                hint="The same model learns from answers that people wrote, without a teacher. This shows what the teacher was worth, and it costs a second training."
                options={[
                  { value: SUGGESTED, label: 'Yes, on a dataset that the app suggests' },
                  ...options.datasets.map((it) => ({
                    value: it.version_id,
                    label: `Yes, on ${it.name}, ${formatNumber(it.rows)} rows`,
                  })),
                  { value: NO_ORDINARY, label: 'No' },
                ]}
                {...form.field('ordinary')}
              />
              <CheckboxField
                label="Test general skills too"
                hint="At the end the student and its untuned self answer general questions. This shows whether it forgot something besides its task, and needs the time of a short test."
                {...form.check('general_skills')}
              />
            </>
          )}
          <div className="ds-budget">
            <NumberField
              label="Budget"
              hint={`For the answers of the teacher and all training together.${repair ? '' : ' The test before the start is not paid from it.'}`}
              {...form.field('budget')}
            />
            <TextField
              label="Currency"
              hint="Three letters, such as EUR."
              maxLength={3}
              {...form.field('currency')}
            />
          </div>
          <Settings form={form} options={options} set={set} isRepair={repair !== undefined} />
        </Form>
      </Card>
      {planned && (
        <Card>
          <h2 ref={result} tabIndex={-1}>
            Plan
          </h2>
          <PlanView
            plan={planned.plan}
            scores={planned.choices.method === 'on_policy'}
            isRepair={repair !== undefined}
            busy={form.busy}
            outdated={outdated}
            overrideReason={answers.overrideReason}
            onChange={change}
          />
          {start.problem && <ErrorState problem={start.problem} compact />}
          <div className="ds-actions">
            <Button
              variant="primary"
              icon="play"
              busy={start.busy}
              blockedReason={
                outdated || form.busy
                  ? 'You changed something. Show the new plan first.'
                  : planned.plan.can_start
                    ? null
                    : 'The plan says what is in the way.'
              }
              onClick={() =>
                void start.run(async () => {
                  const run = await unwrap(
                    engine.POST('/api/v1/distill/runs', {
                      body: { choices: planned.choices, confirmed: planned.plan.digest },
                    }),
                  );
                  await navigate(`/distill/runs/${run.id}`);
                })
              }
            >
              {repair ? 'Start the repair' : 'Start the distillation'}
            </Button>
          </div>
        </Card>
      )}
      <Dialog open={open === 'add'} title="Add prompts" onClose={() => setOpen(null)}>
        <AddPrompts
          lineId={lineId}
          options={options}
          onCancel={() => setOpen(null)}
          onAdded={(added) => {
            use(added);
            setOpen(null);
          }}
        />
      </Dialog>
      <Dialog
        open={open === 'look' && set !== undefined}
        title={set?.name ?? ''}
        size="large"
        onClose={() => setOpen(null)}
      >
        {set && <PromptsView set={set} />}
      </Dialog>
    </>
  );
}

/** Both models of a repair are the same one: before any tuning, and as far as it got. */
function WhoTakesPart({ repair }: { repair: RepairOffer }) {
  const { base_name, first_name, lost } = repair;
  return (
    <>
      <p>
        <strong>{base_name}</strong>, from before any tuning, is the teacher. The student of “
        {first_name}” goes on learning, and becomes a new version. The one from before the repair
        stays as it is.
      </p>
      {lost.length > 0 && (
        <p>
          It clearly dropped in {plural(lost.length, 'skill', 'skills')}: {lost.join(', ')}.
        </p>
      )}
    </>
  );
}

/** The dataset of the student is in the list too when it is not one of the project's any more. */
function taskRows(options: Options, repair: RepairOffer) {
  const rows = options.datasets.map((it) => ({
    value: it.version_id,
    label: `${it.name}, ${formatNumber(it.rows)} rows`,
  }));
  const its = repair.expert_version_id;
  return its === null || rows.some((it) => it.value === its)
    ? rows
    : [{ value: its, label: `What “${repair.first_name}” learned from` }, ...rows];
}

function Settings(props: {
  form: ReturnType<typeof useForm<Values>>;
  options: Options;
  set: PromptSet | undefined;
  /** It goes on with an adapter, and both models did the test already. */
  isRepair: boolean;
}) {
  const { form, options, set, isRepair } = props;
  const scores = form.values.method === 'on_policy';
  return (
    <details className="ds-more">
      <summary>Settings</summary>
      {!isRepair && (
        <>
          <h3>Test before the start</h3>
          <div className="ds-settings">
            <NumberField
              label="Smallest gap"
              unit="points"
              hint="So much better than the untuned student the teacher has to be on your test set. Otherwise the run stops after this test, and only the test has cost something."
              {...form.field('minimum_gap')}
            />
          </div>
        </>
      )}
      {scores ? (
        <ScoreSettings form={form} set={set} />
      ) : (
        <AnswerSettings form={form} options={options} set={set} />
      )}
      <h3>Training of the student</h3>
      <div className="ds-settings">
        <SelectField
          label="Train on"
          options={options.targets.map((it) => ({ value: it.id, label: it.name }))}
          {...form.field('target')}
        />
        <NumberField
          label="Epochs"
          hint="How often the model sees each row."
          {...form.field('epochs')}
        />
        <NumberField
          label="Learning rate"
          hint="How large each step is, for example 2e-4."
          {...form.field('learning_rate')}
        />
        <NumberField
          label="Longest row"
          unit="tokens"
          hint="Longer rows are cut."
          {...form.field('max_length')}
        />
        {!isRepair && (
          <NumberField
            label="Rank"
            hint="The size of the adapter. A higher one can learn more, and needs more memory."
            {...form.field('rank')}
          />
        )}
        <NumberField
          label="Seed"
          hint="The same seed gives the same sample and the same order of rows."
          {...form.field('seed')}
        />
      </div>
      <RadioField<Bits>
        label="Weights"
        hint="Fewer bits need less memory, and the answers can get a little worse."
        options={[
          { value: '16', label: '16 bits (LoRA)' },
          { value: '8', label: '8 bits (QLoRA)' },
          { value: '4', label: '4 bits (QLoRA)' },
        ]}
        inline
        {...form.field('bits')}
      />
      {form.values.keep_reasoning && (
        <Notice tone="info">
          Reasoning steps make the answers longer, so raise the longest answer and the longest row.
        </Notice>
      )}
    </details>
  );
}

interface PartProps {
  form: ReturnType<typeof useForm<Values>>;
  set: PromptSet | undefined;
}

function Sample({ form, set }: PartProps) {
  return (
    <NumberField
      label="Prompts to use"
      optional
      hint={`Empty means all${set ? ` ${promptsInWords(set.count)}` : ''}. A larger sample contains the smaller one.`}
      {...form.field('sample')}
    />
  );
}

/** Only for a teacher that writes. */
function AnswerSettings({ form, options, set }: PartProps & { options: Options }) {
  const several = form.values.answers.trim() !== '1';
  return (
    <>
      <h3>Answers of the teacher</h3>
      <div className="ds-settings">
        <Sample form={form} set={set} />
        <NumberField
          label="Answers for each prompt"
          hint="From 1 to 8. All good ones that differ are kept. Each one costs money."
          {...form.field('answers')}
        />
        <NumberField
          label="Longest answer"
          unit="tokens"
          hint="An answer that does not end before this is left out."
          {...form.field('longest_answer')}
        />
        <NumberField
          label="Temperature"
          optional
          hint={`How freely the teacher chooses its words. Empty means ${several ? options.defaults.several_answers_temperature : 0}.`}
          {...form.field('temperature')}
        />
      </div>
      <CheckboxField
        label="Show the teacher the passages that a prompt cites"
        hint="The student does not see them, unless they are part of the prompt."
        {...form.check('show_passages')}
      />
      <CheckboxField
        label="Learn the reasoning steps too"
        hint="Longer answers, for models that think before they answer. Without it, only the answer is kept."
        {...form.check('keep_reasoning')}
      />
      <h3>Check against the passages</h3>
      <SelectField
        label="Who compares the answers with their passages"
        hint="The app compares numbers, dates and names by itself. A model finds more, and what it costs is not part of the estimate."
        options={[
          { value: '', label: 'Only the app' },
          ...options.judges
            .filter((it) => it.blocked_reason === null)
            .map((it) => ({ value: it.id, label: it.name })),
        ]}
        {...form.field('judge')}
      />
    </>
  );
}

/** Only for a teacher that scores. */
function ScoreSettings({ form, set }: PartProps) {
  return (
    <>
      <h3>Answers of the student, and their scores</h3>
      <div className="ds-settings">
        <Sample form={form} set={set} />
        <NumberField
          label="Longest answer"
          unit="tokens"
          hint="The student stops here, and learns from what it has written. Shorter ones train faster."
          {...form.field('longest_answer')}
        />
        <NumberField
          label="Temperature"
          optional
          hint="How freely the student chooses its words while it learns. Empty means 1."
          {...form.field('temperature')}
        />
        <SelectField<Divergence>
          label="What the student learns"
          hint="How the scores of both models are compared."
          options={[
            { value: 'reverse_kl', label: 'Avoid what the teacher avoids' },
            { value: 'forward_kl', label: 'Cover all that the teacher says' },
            { value: 'jensen_shannon', label: 'Half of both' },
          ]}
          {...form.field('divergence')}
        />
        <SelectField<Bits>
          label="Weights of the teacher"
          hint="Fewer bits need less memory, and its scores can get a little worse."
          options={[
            { value: '16', label: '16 bits' },
            { value: '8', label: '8 bits' },
            { value: '4', label: '4 bits' },
          ]}
          {...form.field('teacher_bits')}
        />
      </div>
    </>
  );
}
