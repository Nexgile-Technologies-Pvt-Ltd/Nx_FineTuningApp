/** Choose what is tested, look at the cost, then start. */
import { type Schemas, unwrap } from '@nexgile/api-client';
import {
  Button,
  Card,
  CheckboxField,
  Dialog,
  ErrorState,
  Form,
  NumberField,
  Notice,
  type Problem,
  Refusal,
  SelectField,
  TextField,
  toProblem,
  useForm,
} from '@nexgile/ui';
import { useEffect, useRef, useState } from 'react';
import { engine } from '../../../app/engine';
import type { Line } from '../WithLine';
import { Downloads, KINDS } from './ComparisonView';
import { money } from '../estimate/ResultView';
import type { Setup } from './OptionsTab';
import type { Prompt } from './Prompts';

type Body = Schemas['FitComparisonInput'];
type Plan = Schemas['FitComparisonPlan'];
type Kind = Schemas['FitOption']['kind'];

const ORDER: Kind[] = ['current_prompt', 'improved_prompt', 'small_model', 'retrieval'];

interface Values {
  testSet: string;
  model: string;
  prompt: string;
  improved: string;
  small: string;
  small2: string;
  length: string;
  test: Record<Kind, boolean>;
  why: Record<Kind, string>;
}

/** The newest prompt is compared with the one that it was made from. */
function pick(prompts: Prompt[]): Pick<Values, 'prompt' | 'improved'> {
  const newest = prompts[0];
  if (!newest) return { prompt: '', improved: '' };
  if (!newest.based_on) return { prompt: newest.id, improved: '' };
  return { prompt: newest.based_on, improved: newest.id };
}

const first = (prompts: Prompt[], setup: Setup): Values => ({
  ...pick(prompts),
  testSet: setup.test_sets[0]?.id ?? '',
  model: setup.model_id ?? '',
  small: '',
  small2: '',
  length: setup.question_tokens === null ? '' : String(setup.question_tokens),
  test: { current_prompt: true, improved_prompt: true, small_model: true, retrieval: true },
  why: { current_prompt: '', improved_prompt: '', small_model: '', retrieval: '' },
});

function toBody(line: Line, values: Values): Body {
  return {
    line_id: line.id,
    test_set_id: values.testSet,
    model_id: values.model,
    prompt_id: values.prompt || null,
    improved_prompt_id: values.improved || null,
    small_models: [...new Set([values.small, values.small2].filter(Boolean))],
    off: Object.fromEntries(
      ORDER.filter((kind) => !values.test[kind]).map((kind) => [kind, values.why[kind].trim()]),
    ),
    question_tokens: values.length ? Number(values.length.replaceAll(',', '')) : null,
  };
}

export function CompareForm(props: {
  line: Line;
  prompts: Prompt[];
  setup: Setup;
  onStarted: () => void;
}) {
  const { line, prompts, setup, onStarted } = props;
  const [planned, setPlanned] = useState<{ body: Body; plan: Plan } | null>(null);
  const [reasons, setReasons] = useState<Partial<Record<Kind, string>>>({});
  const form = useForm<Values>({
    initial: first(prompts, setup),
    validate: (values) => {
      const missing = Object.fromEntries(
        ORDER.filter((kind) => !values.test[kind] && !values.why[kind].trim()).map((kind) => [
          kind,
          'Write why it is not tested.',
        ]),
      );
      setReasons(missing);
      return {
        testSet: values.testSet ? null : 'Choose a test set.',
        model: values.model ? null : 'Choose the model that does this work today.',
        small:
          values.small && values.small === values.model
            ? 'This model already does the work today. Choose a smaller one.'
            : null,
        length:
          values.length === '' || /^[1-9][\d,]*$/.test(values.length)
            ? null
            : 'Enter a whole number above 0, or leave it empty.',
        test: Object.keys(missing).length > 0 ? 'Give a reason for each option that is off.' : null,
      };
    },
    onSubmit: async (values) => {
      const body = toBody(line, values);
      const plan = await unwrap(engine.POST('/api/v1/fit/options/plan', { body }));
      setPlanned({ body, plan });
    },
  });
  const { values, set } = form;
  // a prompt that was just saved is the one that the user wants to test
  const newest = prompts[0]?.id;
  const known = useRef(newest);
  useEffect(() => {
    if (known.current === newest) return;
    known.current = newest;
    const next = pick(prompts);
    set('prompt', next.prompt);
    set('improved', next.improved);
  }, [newest, prompts, set]);
  const models = setup.models.map((it) => ({
    value: it.id,
    label: `${it.name}, ${
      it.here
        ? 'on this computer'
        : it.per_million
          ? `${money(it.per_million)} for 1M tokens`
          : 'price not known'
    }`,
  }));
  const versions = prompts.map((it) => ({ value: it.id, label: `Prompt ${it.number}` }));
  if (setup.test_sets.length === 0)
    return (
      <Card title="Test the cheaper options">
        <p>
          This model line has no test set yet. Every option needs the same questions with known
          answers. Create a test set first, then come back.
        </p>
      </Card>
    );
  return (
    <Card title="Test the cheaper options">
      <Form
        form={form}
        submitLabel="See what it costs"
        blockedReason={line.is_archived ? 'This model line is archived. Restore it first.' : null}
      >
        <div className="fit-choices">
          <SelectField<string>
            label="Test set"
            placeholder="Choose a test set"
            {...form.field('testSet')}
            options={setup.test_sets.map((it) => ({
              value: it.id,
              label: `${it.name}, version ${it.version}, ${it.open_cases} cases`,
            }))}
          />
          <SelectField<string>
            label="Model that does this work today"
            placeholder="Choose a model"
            {...form.field('model')}
            options={models}
          />
          <NumberField
            label="Usual length of a question"
            optional
            unit="tokens"
            hint="The highest cost at a provider is worked out from it."
            {...form.field('length')}
          />
        </div>
        <fieldset className="nx-fieldset nx-stack fit-fields">
          <legend>Options</legend>
          {ORDER.map((kind) => (
            <div key={kind} className="fit-option">
              <CheckboxField
                label={KINDS[kind]}
                checked={values.test[kind]}
                onChange={(on) => form.set('test', { ...values.test, [kind]: on })}
              />
              {values.test[kind] ? (
                <Choice kind={kind} form={form} setup={setup} models={models} versions={versions} />
              ) : (
                <TextField
                  label="Why it is not tested"
                  value={values.why[kind]}
                  error={reasons[kind] ?? null}
                  maxLength={500}
                  onChange={(text) => form.set('why', { ...values.why, [kind]: text })}
                />
              )}
            </div>
          ))}
        </fieldset>
      </Form>
      {planned && (
        <PlanDialog
          {...planned}
          onClose={() => setPlanned(null)}
          onStarted={() => {
            setPlanned(null);
            onStarted();
          }}
        />
      )}
    </Card>
  );
}

type Choices = ReadonlyArray<{ value: string; label: string }>;

function Choice(props: {
  kind: Kind;
  form: ReturnType<typeof useForm<Values>>;
  setup: Setup;
  models: Choices;
  versions: Choices;
}) {
  const { kind, form, setup, models, versions } = props;
  if (kind === 'current_prompt')
    return (
      <SelectField<string>
        label="Prompt that is in use"
        optional
        placeholder="None, start from a plain one"
        {...form.field('prompt')}
        options={versions}
      />
    );
  if (kind === 'improved_prompt')
    return (
      <SelectField<string>
        label="Prompt to compare it with"
        optional
        placeholder="None yet"
        {...form.field('improved')}
        options={versions}
      />
    );
  if (kind === 'small_model')
    return (
      <>
        <SelectField<string>
          label="Smaller model"
          optional
          placeholder="None"
          {...form.field('small')}
          options={models}
        />
        <SelectField<string>
          label="Another one"
          optional
          placeholder="None"
          {...form.field('small2')}
          options={models}
        />
      </>
    );
  return (
    <p>
      {setup.has_passages
        ? 'The model gets the five passages of your documents that share the most words with the question.'
        : 'There are no documents in this project yet, so this option will be left out.'}
    </p>
  );
}

function PlanDialog(props: { body: Body; plan: Plan; onClose: () => void; onStarted: () => void }) {
  const { body, plan, onClose, onStarted } = props;
  const [problem, setProblem] = useState<Problem | null>(null);
  const [busy, setBusy] = useState(false);
  const tested = plan.options.filter((it) => it.not_tested === null);
  const left = plan.options.filter((it) => it.not_tested !== null);
  async function start() {
    setBusy(true);
    setProblem(null);
    try {
      await unwrap(
        engine.POST('/api/v1/fit/options', { body: { ...body, seen_cost: plan.most_cost } }),
      );
      onStarted();
    } catch (error) {
      setProblem(toProblem(error));
      setBusy(false);
    }
  }
  return (
    <Dialog
      open
      title="What this test does"
      onClose={onClose}
      footer={
        <>
          <Button onClick={onClose}>Cancel</Button>
          <Button
            variant="primary"
            busy={busy}
            onClick={() => void start()}
            blockedReason={plan.allowed ? null : plan.budget_reason}
          >
            Start the test
          </Button>
        </>
      }
    >
      <div className="nx-stack">
        <p>
          <strong>
            {plan.most_cost === null
              ? 'The cost is not known.'
              : Number(plan.most_cost.amount_micros) === 0
                ? 'This costs nothing at a provider.'
                : `This costs at most ${money(plan.most_cost)}.`}
          </strong>{' '}
          {plan.cost_note}
        </p>
        {!plan.allowed && (
          <Refusal
            title="The budget does not allow this test"
            rule="No test starts that could go over a budget."
            because={plan.budget_reason}
            nextStep={plan.budget_next_step}
          />
        )}
        <div>
          <p>These options answer the same {plan.cases} cases:</p>
          <ul>
            {tested.map((it) => (
              <li key={it.key}>{it.label}</li>
            ))}
          </ul>
        </div>
        {left.length > 0 && (
          <div>
            <p>These are left out:</p>
            <ul>
              {left.map((it) => (
                <li key={it.key}>
                  {KINDS[it.kind]}. {it.not_tested}
                </li>
              ))}
            </ul>
          </div>
        )}
        <Downloads downloads={left.flatMap((it) => it.downloads)} />
        {plan.starts_plain && (
          <Notice tone="info" title="The test starts from a plain prompt">
            <pre className="fit-prompt" dir="auto">
              {plan.prompt}
            </pre>
          </Notice>
        )}
        {problem && <ErrorState problem={problem} />}
      </div>
    </Dialog>
  );
}
