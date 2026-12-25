/** Choose candidates and settings, see what would happen, and confirm once. */
import { unwrap } from '@nexgile/api-client';
import {
  Button,
  Card,
  CheckboxField,
  EmptyState,
  ErrorState,
  Form,
  formatDateTime,
  formatNumber,
  Load,
  Notice,
  NumberField,
  PageHeader,
  RadioField,
  SelectField,
  TextField,
  useForm,
  useRequest,
} from '@nexgile/ui';
import { useRef, useState } from 'react';
import { Link, useNavigate } from 'react-router';
import { engine } from '../../app/engine';
import type { ScreenProps } from '../../app/feature';
import {
  type Bits,
  type OwnChoices,
  problemsOf,
  startValues,
  toChoices,
  type LaunchValues,
} from './choices';
import { type Choices, type Options, type Plan, placeOf, useAction } from './data';
import { ModelChoice } from './ModelChoice';
import { PlanView } from './PlanView';
import { WithLine } from './WithLine';
import './training.css';

type DatasetOption = Options['datasets'][number];
type TargetOption = Options['targets'][number];

function datasetOptions(options: Options, kind: DatasetOption['kinds'][number]) {
  return options.datasets
    .filter((it) => it.kinds.length === 0 || it.kinds.includes(kind))
    .map((it) => ({
      value: it.version_id,
      label: `${it.name}, ${formatNumber(it.train_rows)} rows`,
      ...(it.blocked_reason !== null && { blockedReason: it.blocked_reason }),
    }));
}

/** What the chosen computer cannot do, with the reason for each (DSK-7). */
function Limits({ target }: { target: TargetOption }) {
  if (target.limits.length === 0) return null;
  return (
    <Notice tone="info" title={`What does not work on ${target.name}`}>
      <ul className="tr-limits">
        {target.limits.map((limit) => (
          <li key={limit.choice}>
            <strong>{limit.name}.</strong> {limit.reason}
          </li>
        ))}
      </ul>
    </Notice>
  );
}

function Launch(props: { options: Options; projectId: string; lineId: string }) {
  const { options, projectId, lineId } = props;
  const navigate = useNavigate();
  const [own, setOwn] = useState<Readonly<Record<string, OwnChoices>>>({});
  const [planned, setPlanned] = useState<{ choices: Choices; plan: Plan } | null>(null);
  const result = useRef<HTMLHeadingElement>(null);
  const start = useAction();
  const again = useAction();

  const choicesOf = (values: LaunchValues, mine = own) =>
    toChoices(values, mine, options, { projectId, lineId });

  async function makePlan(choices: Choices) {
    const plan = await unwrap(engine.POST('/api/v1/training/plan', { body: choices }));
    setPlanned({ choices, plan });
  }

  const form = useForm<LaunchValues>({
    initial: startValues(options, formatDateTime(new Date())),
    validate: (now) => problemsOf(now, options),
    onSubmit: async (values) => {
      await makePlan(choicesOf(values));
      result.current?.focus();
    },
  });
  const { values } = form;

  /** A change for one candidate gives a new plan at once. */
  const changeOwn = (modelId: string, change: OwnChoices) => {
    const next = { ...own, [modelId]: { ...own[modelId], ...change } };
    setOwn(next);
    void again.run(() => makePlan(choicesOf(values, next)));
  };

  // The estimate and the money belong to the choices that were sent, and to no others.
  const wrong = Object.keys(problemsOf(values, options)).length > 0;
  const outdated =
    planned !== null &&
    (wrong || JSON.stringify(choicesOf(values)) !== JSON.stringify(planned.choices));

  const chats = datasetOptions(options, 'chat');
  const target = options.targets.find((it) => it.id === values.target);
  const noPairs = target?.limits.some((it) => it.choice === 'dpo');
  const pairs = datasetOptions(options, 'preference').map((it) =>
    noPairs ? { ...it, blockedReason: 'needs a GPU server' } : it,
  );
  const targets = options.targets.map((it) => ({
    value: it.id,
    label: it.gpus.length > 0 ? `${it.name} (${it.gpus.join(', ')})` : `${it.name} (no GPU)`,
  }));

  return (
    <>
      <Card title="What to train">
        <Form form={form} submitLabel={planned ? 'Show the new plan' : 'Show the plan'}>
          <TextField label="Name" maxLength={100} {...form.field('name')} />
          <ModelChoice
            models={options.models}
            chosen={values.models}
            usesMlx={target?.uses_mlx ?? false}
            onChange={(models) => form.set('models', models)}
            error={form.errors.models ?? null}
          />
          <SelectField
            label="Dataset version"
            hint="All candidates learn from the same rows."
            placeholder="Choose a dataset version"
            options={chats}
            {...form.field('dataset')}
          />
          <RadioField<Bits>
            label="Weights"
            hint="Fewer bits need less memory, and the answers can get a little worse. The plan shows the size for each model."
            options={[
              { value: '16', label: '16 bits (LoRA)' },
              { value: '8', label: '8 bits (QLoRA)' },
              { value: '4', label: '4 bits (QLoRA)' },
            ]}
            inline
            {...form.field('bits')}
          />
          <SelectField label="Train on" options={targets} {...form.field('target')} />
          {target && <Limits target={target} />}
          {pairs.length > 0 && (
            <SelectField
              label="Then learn from preferences"
              optional
              hint="A second part that starts from the first one. It learns which of two answers is better (DPO)."
              options={[{ value: 'none', label: 'Leave it out' }, ...pairs]}
              {...form.field('preferences')}
              value={values.preferences || 'none'}
              onChange={(value) => form.set('preferences', value === 'none' ? '' : value)}
            />
          )}
          <details className="tr-more">
            <summary>Settings</summary>
            <div className="tr-settings">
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
                label="Batch size"
                hint="Rows on the GPU at the same moment. Fewer need less memory."
                {...form.field('batch_size')}
              />
              <NumberField
                label="Batches per step"
                hint="Added up before the model changes."
                {...form.field('gradient_accumulation')}
              />
              <NumberField
                label="Longest row"
                unit="tokens"
                hint="Longer rows are cut. The run page says how many."
                {...form.field('max_length')}
              />
              <NumberField
                label="Warm-up"
                unit="%"
                hint="The part of the steps in which the learning rate rises."
                {...form.field('warmup')}
              />
              <NumberField
                label="Rank"
                hint="The size of the adapter. A higher one can learn more, and needs more memory."
                {...form.field('rank')}
              />
              <NumberField
                label="Alpha"
                hint="How strongly the adapter counts, usually twice the rank."
                {...form.field('alpha')}
              />
              <NumberField
                label="Dropout"
                unit="%"
                hint="Leaves out parts by chance, against learning by heart."
                {...form.field('dropout')}
              />
              <NumberField
                label="Seed"
                hint="The same seed gives the same order of rows."
                {...form.field('seed')}
              />
              {values.preferences && (
                <>
                  <NumberField label="Epochs for preferences" {...form.field('dpo_epochs')} />
                  <NumberField
                    label="Learning rate for preferences"
                    {...form.field('dpo_learning_rate')}
                  />
                  <NumberField
                    label="Beta"
                    hint="A higher one keeps the model closer to where it started."
                    {...form.field('dpo_beta')}
                  />
                </>
              )}
            </div>
            <CheckboxField
              label="Stop early"
              hint="Ends the run when the validation loss does not get lower any more."
              {...form.check('early_stopping')}
            />
            {values.early_stopping && (
              <NumberField
                label="Checks without a lower loss before it stops"
                {...form.field('patience')}
              />
            )}
          </details>
        </Form>
      </Card>
      {again.problem && <ErrorState problem={again.problem} compact />}
      {planned && (
        <Card>
          <h2 ref={result} tabIndex={-1}>
            Plan
          </h2>
          <PlanView
            plan={planned.plan}
            own={own}
            busy={again.busy}
            outdated={outdated}
            onChangeOwn={changeOwn}
          />
          {start.problem && <ErrorState problem={start.problem} compact />}
          <StartButton
            plan={planned.plan}
            busy={start.busy}
            outdated={outdated || again.busy}
            onStart={() =>
              void start.run(async () => {
                const launch = await unwrap(
                  engine.POST('/api/v1/training/launches', {
                    body: {
                      choices: planned.choices,
                      confirmed: planned.plan.candidates
                        .filter((it) => it.can_start)
                        .map((it) => it.digest ?? ''),
                    },
                  }),
                );
                await navigate(`/training/launches/${launch.id}`);
              })
            }
          />
        </Card>
      )}
    </>
  );
}

function StartButton(props: { plan: Plan; busy: boolean; outdated: boolean; onStart: () => void }) {
  const ready = props.plan.candidates.filter((it) => it.can_start).length;
  const all = props.plan.candidates.length;
  let reason: string | null = null;
  if (props.outdated) reason = 'You changed something. Show the new plan first.';
  else if (!props.plan.can_start)
    reason = 'No candidate can start. The plan says what is in the way.';
  const what = ready === 1 ? '1 run' : `${ready} runs`;
  return (
    <div className="tr-start">
      <Button
        variant="primary"
        icon="play"
        busy={props.busy}
        blockedReason={reason}
        onClick={props.onStart}
      >
        {ready === 0 ? 'Start' : ready === all ? `Start ${what}` : `Start ${what} of ${all}`}
      </Button>
    </div>
  );
}

export function LaunchScreen(props: ScreenProps) {
  return (
    <WithLine path="/training/new" screen={props}>
      {(projectId, lineId) => (
        // A form that was filled in for one line must not stay for another.
        <LaunchOfLine key={lineId} projectId={projectId} lineId={lineId} />
      )}
    </WithLine>
  );
}

function LaunchOfLine({ projectId, lineId }: { projectId: string; lineId: string }) {
  const options = useRequest(
    (signal) =>
      unwrap(
        engine.GET('/api/v1/training/options', {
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
        trail={<Link to={`/training?${placeOf(projectId, lineId)}`}>Training</Link>}
      >
        Train several base models on the same data, and compare them. Nothing starts before you have
        seen the plan and confirmed it.
      </PageHeader>
      <Load
        state={options}
        loadingLabel="Loading models and datasets"
        isEmpty={(data) => data.models.length === 0 || data.datasets.length === 0}
        whenEmpty={
          <EmptyState title="Training needs a model and a dataset">
            Add a base model in the catalogue, and freeze a dataset version of this project. Then
            come back.
          </EmptyState>
        }
      >
        {(data) => <Launch options={data} projectId={projectId} lineId={lineId} />}
      </Load>
    </div>
  );
}
