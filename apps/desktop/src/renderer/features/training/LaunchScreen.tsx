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
  KeyValueList,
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
import { MethodCard, Setting, UseAll, useAdvice } from './advice';
import {
  type Bits,
  type OwnChoices,
  hasChecks,
  onlyPairs,
  problemsOf,
  type SchedulerName,
  startValues,
  toChoices,
  type LaunchValues,
  valuesLike,
} from './choices';
import {
  type Choices,
  type Options,
  type Plan,
  placeOf,
  type Run,
  type RunSettings,
  useAction,
} from './data';
import { MethodChoice } from './MethodChoice';
import { ModelChoice } from './ModelChoice';
import { PlanView } from './PlanView';
import { Ways } from './Ways';
import { WithLine } from './WithLine';
import { fieldName, settingValue, tuningName } from './words';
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

const SCHEDULERS: ReadonlyArray<{ value: SchedulerName; label: string }> = [
  { value: 'linear', label: 'Falls evenly' },
  { value: 'cosine', label: 'Falls along a curve' },
  { value: 'constant', label: 'Stays the same' },
];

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

interface Like {
  run: Run;
  settings: RunSettings;
}

function Launch(props: {
  options: Options;
  projectId: string;
  lineId: string;
  /** The run whose choices the form begins with. */
  like: Like | null;
}) {
  const { options, projectId, lineId, like } = props;
  const navigate = useNavigate();
  const [own, setOwn] = useState<Readonly<Record<string, OwnChoices>>>({});
  const [planned, setPlanned] = useState<{ choices: Choices; plan: Plan } | null>(null);
  const result = useRef<HTMLHeadingElement>(null);
  const [unusualIsFine, setUnusualIsFine] = useState(false);
  const start = useAction();
  const again = useAction();

  async function makePlan(choices: Choices) {
    const plan = await unwrap(engine.POST('/api/v1/training/plan', { body: choices }));
    setPlanned({ choices, plan });
    setUnusualIsFine(false);
  }

  const first = startValues(options, formatDateTime(new Date()));
  const form = useForm<LaunchValues>({
    initial: like ? valuesLike(first, like.run, like.settings) : first,
    validate: (now) => problemsOf(now, options),
    onSubmit: async (values) => {
      await makePlan(choicesOf(values));
      result.current?.focus();
    },
  });
  const { values } = form;
  const advice = useAdvice(options, form, { projectId, lineId }, like !== null);
  const choicesOf = (now: LaunchValues, mine = own) =>
    toChoices(now, mine, advice.now, { projectId, lineId }, options.begin);
  const about = { advice, form };
  const { begin } = options;
  const pairsOnly = onlyPairs(values, begin);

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

  // All candidates share the settings, so each value is asked about once.
  const unusual = [
    ...new Map(
      (planned?.plan.candidates ?? [])
        .filter((it) => it.can_start)
        .flatMap((it) => it.unusual)
        .map((one) => [one.field, one]),
    ).values(),
  ];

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
          {begin ? (
            <>
              <KeyValueList
                items={[
                  {
                    label: 'Goes on from the adapter of',
                    value: <Link to={`/training/runs/${begin.run_id}`}>{begin.run_name}</Link>,
                  },
                  {
                    label: 'Base model',
                    value:
                      options.models.find((it) => it.id === begin.model_id)?.name ?? begin.model_id,
                  },
                  {
                    label: 'Rank and alpha',
                    value: `${begin.adapter.rank} and ${begin.adapter.alpha}`,
                  },
                ]}
              />
              <SelectField
                label="Preference pairs"
                hint="Each pair has a better and a worse answer. The model learns the difference."
                placeholder="Choose a dataset version"
                options={pairs}
                {...form.field('preferences')}
              />
            </>
          ) : (
            <>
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
                options={
                  pairs.length > 0
                    ? [...chats, { value: 'none', label: 'None: learn only from preference pairs' }]
                    : chats
                }
                {...form.field('dataset')}
                value={values.dataset || (values.preferences ? 'none' : '')}
                onChange={(value) => {
                  form.set('dataset', value === 'none' ? '' : value);
                  // DPO needs a first part, and ORPO learns from pairs alone.
                  if (value === 'none' && values.pairs_method === 'dpo')
                    form.set('pairs_method', 'orpo');
                }}
              />
            </>
          )}
          <SelectField label="Train on" options={targets} {...form.field('target')} />
          {target && <Limits target={target} />}
          {!begin && pairs.length > 0 && (
            <SelectField
              label={values.dataset ? 'Then learn from preferences' : 'Preference pairs'}
              optional={values.dataset !== ''}
              hint={
                values.dataset
                  ? 'A second part that starts from the first one. It learns which of two answers is better.'
                  : 'Each pair has a better and a worse answer.'
              }
              options={[{ value: 'none', label: 'Leave it out' }, ...pairs]}
              {...form.field('preferences')}
              value={values.preferences || 'none'}
              onChange={(value) => form.set('preferences', value === 'none' ? '' : value)}
            />
          )}
          <MethodChoice
            advice={advice}
            form={form}
            pairsOnly={pairsOnly}
            begin={begin !== null}
            place={{ projectId, lineId }}
          />
          <MethodCard advice={advice} />
          <Setting name="bits" {...about}>
            {(what) => (
              <RadioField<Bits>
                label="Weights"
                hint={`${what} The plan shows the size for each model.`}
                options={(['16', '8', '4'] as const).map((bits) => ({
                  value: bits,
                  label: `${bits} bits (${tuningName(values.tuning, Number(bits))})`,
                  ...(bits !== '16' &&
                    values.tuning === 'none' && {
                      blockedReason: 'Full tuning trains every weight, and needs 16 bits.',
                    }),
                }))}
                inline
                {...form.field('bits')}
              />
            )}
          </Setting>
          <details className="tr-more">
            <summary>Settings</summary>
            <UseAll {...about} />
            <div className="tr-settings">
              {!pairsOnly && (
                <>
                  <Setting name="epochs" {...about}>
                    {(what) => <NumberField label="Epochs" hint={what} {...form.field('epochs')} />}
                  </Setting>
                  <Setting name="learning_rate" {...about}>
                    {(what) => (
                      <NumberField
                        label="Learning rate"
                        hint={what}
                        {...form.field('learning_rate')}
                      />
                    )}
                  </Setting>
                  <Setting name="scheduler" {...about}>
                    {(what) => (
                      <SelectField<SchedulerName>
                        label="Course of the learning rate"
                        hint={what}
                        options={SCHEDULERS}
                        {...form.field('scheduler')}
                      />
                    )}
                  </Setting>
                  <Setting name="warmup" {...about}>
                    {(what) => (
                      <NumberField label="Warm-up" unit="%" hint={what} {...form.field('warmup')} />
                    )}
                  </Setting>
                </>
              )}
              <Setting name="batch_size" {...about}>
                {(what) => (
                  <NumberField label="Batch size" hint={what} {...form.field('batch_size')} />
                )}
              </Setting>
              <Setting name="gradient_accumulation" {...about}>
                {(what) => (
                  <NumberField
                    label="Batches per step"
                    hint={what}
                    {...form.field('gradient_accumulation')}
                  />
                )}
              </Setting>
              <Setting name="max_length" {...about}>
                {(what) => (
                  <NumberField
                    label="Longest row"
                    unit="tokens"
                    hint={what}
                    {...form.field('max_length')}
                  />
                )}
              </Setting>
              {!begin && values.tuning !== 'none' && (
                <>
                  <Setting name="rank" {...about}>
                    {(what) => <NumberField label="Rank" hint={what} {...form.field('rank')} />}
                  </Setting>
                  <Setting name="alpha" {...about}>
                    {(what) => <NumberField label="Alpha" hint={what} {...form.field('alpha')} />}
                  </Setting>
                  <Setting name="dropout" {...about}>
                    {(what) => (
                      <NumberField
                        label="Dropout"
                        unit="%"
                        hint={what}
                        {...form.field('dropout')}
                      />
                    )}
                  </Setting>
                </>
              )}
              <Setting name="seed" {...about}>
                {(what) => <NumberField label="Seed" hint={what} {...form.field('seed')} />}
              </Setting>
              {values.preferences && (
                <>
                  <Setting name="dpo_epochs" {...about}>
                    {(what) => (
                      <NumberField
                        label={pairsOnly ? 'Epochs' : 'Epochs for preferences'}
                        hint={what}
                        {...form.field('dpo_epochs')}
                      />
                    )}
                  </Setting>
                  <Setting name="dpo_learning_rate" {...about}>
                    {(what) => (
                      <NumberField
                        label={pairsOnly ? 'Learning rate' : 'Learning rate for preferences'}
                        hint={what}
                        {...form.field('dpo_learning_rate')}
                      />
                    )}
                  </Setting>
                  <Setting name="dpo_beta" {...about}>
                    {(what) => <NumberField label="Beta" hint={what} {...form.field('dpo_beta')} />}
                  </Setting>
                </>
              )}
            </div>
            {hasChecks(values, options) ? (
              <>
                <CheckboxField
                  label="Stop early"
                  hint="Ends the run when the validation loss does not get lower any more. The checkpoint with the lowest loss is always the result."
                  {...form.check('early_stopping')}
                />
                <div className="tr-settings">
                  {values.early_stopping && (
                    <>
                      <Setting name="patience" {...about}>
                        {(what) => (
                          <NumberField
                            label="Checks without a lower loss before it stops"
                            hint={what}
                            {...form.field('patience')}
                          />
                        )}
                      </Setting>
                      <NumberField
                        label="Smallest improvement that counts"
                        hint="The loss has to fall by more than this. With 0, each lower loss counts."
                        {...form.field('min_change')}
                      />
                    </>
                  )}
                  <NumberField
                    label="Steps between two checks"
                    hint="Leave it empty for ten checks in each part."
                    {...form.field('every_steps')}
                  />
                </div>
              </>
            ) : (
              <Notice tone="warn" title="Early stopping is off">
                The chosen dataset has no validation rows, so nobody can see when the model starts
                to learn the rows by heart. The last checkpoint is the result.
              </Notice>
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
          {unusual.length > 0 && (
            <Notice tone="warn" title="Some values are outside their safe range">
              <ul className="tr-limits">
                {unusual.map((one) => (
                  <li key={one.field}>
                    <strong>
                      {fieldName(one.field)}: {settingValue(one.field, one.value)}.
                    </strong>{' '}
                    Safe is {settingValue(one.field, one.safe_low)} to{' '}
                    {settingValue(one.field, one.safe_high)}. {one.why}
                  </li>
                ))}
              </ul>
              <CheckboxField
                label="Start with these values anyway"
                checked={unusualIsFine}
                onChange={setUnusualIsFine}
              />
            </Notice>
          )}
          {start.problem && <ErrorState problem={start.problem} compact />}
          <StartButton
            plan={planned.plan}
            busy={start.busy}
            outdated={outdated || again.busy}
            unconfirmed={unusual.length > 0 && !unusualIsFine}
            onStart={() =>
              void start.run(async () => {
                const launch = await unwrap(
                  engine.POST('/api/v1/training/launches', {
                    body: {
                      choices: planned.choices,
                      confirmed: planned.plan.candidates
                        .filter((it) => it.can_start)
                        .map((it) => it.digest ?? ''),
                      confirmed_unusual: unusual.map((one) => one.field),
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

function StartButton(props: {
  plan: Plan;
  busy: boolean;
  outdated: boolean;
  unconfirmed: boolean;
  onStart: () => void;
}) {
  const ready = props.plan.candidates.filter((it) => it.can_start).length;
  const all = props.plan.candidates.length;
  let reason: string | null = null;
  if (props.outdated) reason = 'You changed something. Show the new plan first.';
  else if (!props.plan.can_start)
    reason = 'No candidate can start. The plan says what is in the way.';
  else if (props.unconfirmed) reason = 'Confirm the values outside their safe range first.';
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
      {(projectId, lineId) => {
        const startRun = props.query.get('start_run');
        const likeRun = props.query.get('like_run');
        // A form that was filled in for one line must not stay for another.
        const key = `${lineId} ${startRun} ${likeRun}`;
        return <LaunchOfLine key={key} {...{ projectId, lineId, startRun, likeRun }} />;
      }}
    </WithLine>
  );
}

function LaunchOfLine(props: {
  projectId: string;
  lineId: string;
  /** The run whose adapter the new one goes on from. */
  startRun: string | null;
  /** The run whose choices the form begins with, for example the best trial of a search. */
  likeRun: string | null;
}) {
  const { projectId, lineId, startRun, likeRun } = props;
  const options = useRequest(
    (signal) =>
      unwrap(
        engine.GET('/api/v1/training/options', {
          params: {
            query: {
              project_id: projectId,
              line_id: lineId,
              ...(startRun && { start_run_id: startRun }),
            },
          },
          signal,
        }),
      ),
    [projectId, lineId, startRun],
  );
  const like = useRequest(
    async (signal): Promise<Like | null> => {
      if (likeRun === null) return null;
      const about = { params: { path: { run_id: likeRun } }, signal };
      const [run, settings] = await Promise.all([
        unwrap(engine.GET('/api/v1/training/runs/{run_id}', about)),
        unwrap(engine.GET('/api/v1/training/runs/{run_id}/settings', about)),
      ]);
      return { run, settings };
    },
    [likeRun],
  );
  return (
    <div className="nx-stack">
      <PageHeader
        title={startRun ? 'Learn from preferences' : 'New training'}
        trail={<Link to={`/training?${placeOf(projectId, lineId)}`}>Training</Link>}
      >
        {startRun
          ? 'Teach a trained model which of two answers is better.'
          : 'Train several base models on the same data, and compare them.'}{' '}
        Nothing starts before you have seen the plan and confirmed it.
      </PageHeader>
      {!startRun && <Ways place={placeOf(projectId, lineId)} />}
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
        {(data) => (
          <Load state={like} loadingLabel="Loading the settings of the run">
            {(found) => (
              <>
                {found && (
                  <p>
                    The form begins with the settings of{' '}
                    <Link to={`/training/runs/${found.run.id}`}>{found.run.name}</Link>.
                  </p>
                )}
                <Launch options={data} projectId={projectId} lineId={lineId} like={found} />
              </>
            )}
          </Load>
        )}
      </Load>
    </div>
  );
}
