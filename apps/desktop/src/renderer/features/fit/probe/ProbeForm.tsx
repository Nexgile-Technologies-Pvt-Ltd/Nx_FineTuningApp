/** Choose what is asked, look at the cost, then start. */
import { type Schemas, unwrap } from '@nexgile/api-client';
import {
  Button,
  Card,
  Dialog,
  ErrorState,
  Form,
  NumberField,
  Notice,
  Refusal,
  SelectField,
  formatNumber,
  plural,
  useForm,
} from '@nexgile/ui';
import { useState } from 'react';
import { engine } from '../../../app/engine';
import { money } from '../estimate/ResultView';
import { useWork } from '../watch/useWork';
import type { Line } from '../WithLine';
import type { ProbeSetup } from './words';

type Body = Schemas['FitProbeInput'];
type Plan = Schemas['FitProbePlan'];

interface Values {
  dataset: string;
  model: string;
  testSet: string;
  rows: string;
  answers: string;
}

const whole = (text: string) => (/^\d[\d,]*$/.test(text) ? Number(text.replaceAll(',', '')) : null);
const within = (text: string, least: number, most: number) => {
  const value = whole(text);
  return value !== null && value >= least && value <= most
    ? null
    : `Enter a whole number from ${least} to ${most}.`;
};

/** What has to be there first, in the order in which it is made. */
function missing(line: Line, setup: ProbeSetup): string | null {
  if (line.is_archived) return 'This model line is archived. Restore it first.';
  if (setup.datasets.length === 0)
    return 'This model line has no dataset with training rows. Make one first.';
  if (setup.test_sets.length === 0)
    return 'This model line has no test set. Its graders decide which answers are right, so make one first.';
  if (!setup.models.some((it) => it.can_answer))
    return 'No model that you could tune can answer now. Download one, or connect a server that offers it.';
  return null;
}

export function ProbeForm(props: {
  line: Line;
  setup: ProbeSetup;
  isRunning: boolean;
  onStarted: () => void;
}) {
  const { line, setup, isRunning, onStarted } = props;
  const [planned, setPlanned] = useState<{ body: Body; plan: Plan } | null>(null);
  const ready = setup.models.filter((it) => it.can_answer);
  const form = useForm<Values>({
    initial: {
      dataset: setup.datasets[0]?.id ?? '',
      model: ready.length === 1 ? (ready[0]?.id ?? '') : '',
      testSet: setup.test_sets[0]?.id ?? '',
      rows: String(setup.usual_rows),
      answers: String(setup.usual_answers),
    },
    validate: (values) => ({
      dataset: values.dataset ? null : 'Choose a dataset.',
      model: values.model ? null : 'Choose the model that you want to tune.',
      testSet: values.testSet ? null : 'Choose a test set.',
      rows: within(values.rows, 1, setup.most_rows),
      answers: within(values.answers, 2, setup.most_answers),
    }),
    onSubmit: async (values) => {
      const body: Body = {
        line_id: line.id,
        dataset_version_id: values.dataset,
        model_id: values.model,
        test_set_id: values.testSet,
        rows: whole(values.rows) ?? setup.usual_rows,
        answers: whole(values.answers) ?? setup.usual_answers,
      };
      setPlanned({ body, plan: await unwrap(engine.POST('/api/v1/fit/probes/plan', { body })) });
    },
  });
  if (!setup.can_grade)
    return (
      <Notice tone="info" title="This check does not work in this version yet">
        The app cannot use the graders of a test set for single answers yet. A comparison of texts
        would call right answers wrong, so the app does not start without them.
      </Notice>
    );
  const chosen = ready.find((it) => it.id === form.values.model);
  return (
    <Card title="Ask the base model">
      <Form
        form={form}
        submitLabel="See what it costs"
        blockedReason={
          missing(line, setup) ?? (isRunning ? 'Wait until the check above has ended.' : null)
        }
      >
        <div className="fit-choices">
          <SelectField<string>
            label="Dataset"
            placeholder="Choose a dataset"
            {...form.field('dataset')}
            options={setup.datasets.map((it) => ({
              value: it.id,
              label: `${it.name}, version ${it.version}${it.is_draft ? ' (draft)' : ''}, ${plural(it.training_rows, 'training row', 'training rows')}`,
            }))}
          />
          <SelectField<string>
            label="Base model that you want to tune"
            placeholder="Choose a model"
            hint={chosen?.detail}
            {...form.field('model')}
            options={ready.map((it) => ({ value: it.id, label: it.name }))}
          />
          <SelectField<string>
            label="Test set"
            placeholder="Choose a test set"
            hint="Its graders decide whether an answer is right."
            {...form.field('testSet')}
            options={setup.test_sets.map((it) => ({
              value: it.id,
              label: `${it.name}, version ${it.version}`,
            }))}
          />
          <NumberField
            label="Rows to ask"
            hint="More rows make the result more certain. They cost more."
            {...form.field('rows')}
          />
          <NumberField
            label="Answers for each row"
            hint="A row is known only when all of them are right."
            {...form.field('answers')}
          />
        </div>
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

function PlanDialog(props: { body: Body; plan: Plan; onClose: () => void; onStarted: () => void }) {
  const { body, plan, onClose, onStarted } = props;
  const { busy, problem, run } = useWork(async () => {
    await unwrap(
      engine.POST('/api/v1/fit/probes', { body: { ...body, seen_cost: plan.most_cost } }),
    );
    onStarted();
  });
  return (
    <Dialog
      open
      title="What this check does"
      onClose={onClose}
      footer={
        <>
          <Button onClick={onClose}>Cancel</Button>
          <Button
            variant="primary"
            busy={busy}
            onClick={() => void run()}
            blockedReason={plan.allowed ? null : plan.budget_reason}
          >
            Ask the model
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
        <p>
          The app asks {formatNumber(plan.rows)} of {plural(plan.can_ask, 'row', 'rows')},{' '}
          {body.answers} times each. That makes {plural(plan.questions, 'question', 'questions')}.{' '}
          {plan.where}
        </p>
        {plan.judges.length > 0 && (
          <p>
            {plan.judges.join(' and ')} grades each answer, which takes up to{' '}
            {plural(plan.questions * plan.judges.length, 'more question', 'more questions')}.
          </p>
        )}
        {plan.left_out.length > 0 && (
          <>
            <p>These rows cannot be asked:</p>
            <ul>
              {plan.left_out.map((it) => (
                <li key={it.reason}>
                  {plural(it.rows, 'row', 'rows')}: {it.reason}
                </li>
              ))}
            </ul>
          </>
        )}
        {!plan.allowed && (
          <Refusal
            title="The budget does not allow this check"
            rule="Nothing starts that could go over a budget."
            because={plan.budget_reason}
            nextStep={plan.budget_next_step}
          />
        )}
        {problem && <ErrorState problem={problem} />}
      </div>
    </Dialog>
  );
}
