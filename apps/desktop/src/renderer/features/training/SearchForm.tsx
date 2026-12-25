/** Choose what a search may change and what it may cost, see the plan, and confirm once. */
import { unwrap } from '@nexgile/api-client';
import {
  Button,
  Card,
  CheckboxField,
  EmptyState,
  ErrorState,
  Form,
  formatMemory,
  formatDateTime,
  formatDuration,
  formatMoney,
  formatNumber,
  Icon,
  KeyValueList,
  Load,
  NO_VALUE,
  Notice,
  NumberField,
  PageHeader,
  plural,
  Refusal,
  SelectField,
  TextField,
  useForm,
  useRequest,
} from '@nexgile/ui';
import { useId, useRef, useState } from 'react';
import { Link, useNavigate } from 'react-router';
import { engine } from '../../app/engine';
import type { ScreenProps } from '../../app/feature';
import {
  big,
  type Options,
  placeOf,
  type SearchChoices,
  type SearchPlan,
  type SearchSetting,
  useAction,
} from './data';
import {
  type OwnRange,
  type RangeInForm,
  rangeProblem,
  rangesOf,
  type SearchValues,
  searchProblems,
  startSearch,
  toSearch,
} from './search';
import './training.css';
import { WithLine } from './WithLine';
import { costRange, fieldName, timeRange } from './words';

export function SearchForm(props: ScreenProps) {
  return (
    <WithLine path="/training/searches/new" screen={props}>
      {(projectId, lineId) => <SearchOfLine key={lineId} {...{ projectId, lineId }} />}
    </WithLine>
  );
}

function SearchOfLine({ projectId, lineId }: { projectId: string; lineId: string }) {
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
        title="Search for good settings"
        trail={<Link to={`/training?${placeOf(projectId, lineId)}`}>Training</Link>}
      >
        The app trains one base model several times with other settings, and compares the results
        with your validation rows. It never uses the rows of a test set, and it never goes over your
        limits.
      </PageHeader>
      <Load
        state={options}
        loadingLabel="Loading models and datasets"
        isEmpty={(data) => data.models.length === 0 || data.datasets.length === 0}
        whenEmpty={
          <EmptyState title="A search needs a model and a dataset">
            Add a base model in the catalogue, and freeze a dataset version of this project. Then
            come back.
          </EmptyState>
        }
      >
        {(data) => <Choose options={data} projectId={projectId} lineId={lineId} />}
      </Load>
    </div>
  );
}

function Choose(props: { options: Options; projectId: string; lineId: string }) {
  const { options, projectId, lineId } = props;
  const navigate = useNavigate();
  const [planned, setPlanned] = useState<{ choices: SearchChoices; plan: SearchPlan } | null>(null);
  const [offered, setOffered] = useState<readonly SearchSetting[]>([]);
  const result = useRef<HTMLHeadingElement>(null);
  const start = useAction();
  const form = useForm<SearchValues>({
    initial: startSearch(options, formatDateTime(new Date())),
    validate: (now) => searchProblems(now, rangesOf(offered, now.ranges)),
    onSubmit: async (now) => {
      const choices = choicesOf(now);
      const plan = await unwrap(engine.POST('/api/v1/training/searches/plan', { body: choices }));
      setPlanned({ choices, plan });
      result.current?.focus();
    },
  });
  const { values } = form;
  const ranges = rangesOf(offered, values.ranges);
  const choicesOf = (now: SearchValues) =>
    toSearch(now, rangesOf(offered, now.ranges), { projectId, lineId });

  const { model, dataset, target } = values;
  const settings = useRequest(
    async (signal) => {
      if (!dataset) return [];
      const found = await unwrap(
        engine.POST('/api/v1/training/searches/settings', {
          body: {
            project_id: projectId,
            line_id: lineId,
            dataset_version_id: dataset,
            model_ids: model ? [model] : [],
            target_id: target,
            changed: {},
          },
          signal,
        }),
      );
      setOffered(found);
      return found;
    },
    [projectId, lineId, model, dataset, target],
  );

  const mlx = options.targets.find((it) => it.id === target)?.uses_mlx ?? false;
  const wrong = Object.keys(searchProblems(values, ranges)).length > 0;
  const outdated =
    planned !== null &&
    (wrong || JSON.stringify(choicesOf(values)) !== JSON.stringify(planned.choices));

  return (
    <>
      <Card title="What to search">
        <Form form={form} submitLabel={planned ? 'Show the new plan' : 'Show the plan'}>
          <TextField label="Name" maxLength={100} {...form.field('name')} />
          <SelectField
            label="Base model"
            placeholder="Choose a model"
            options={options.models.map((it) => {
              const blocked = it.blocked_reason ?? (mlx ? it.mlx_reason : null);
              return {
                value: it.id,
                label: it.here ? it.name : `${it.name}, not on this computer yet`,
                ...(blocked !== null && { blockedReason: blocked }),
              };
            })}
            {...form.field('model')}
          />
          <SelectField
            label="Dataset version"
            hint="Trials are compared by their loss on its validation rows."
            placeholder="Choose a dataset version"
            options={options.datasets
              .filter((it) => it.kinds.length === 0 || it.kinds.includes('chat'))
              .map((it) => {
                const blocked =
                  it.blocked_reason ??
                  (it.validation_rows === 0 ? 'has no validation rows to compare with' : null);
                return {
                  value: it.version_id,
                  label: `${it.name}, ${formatNumber(it.train_rows)} rows and ${formatNumber(it.validation_rows)} to check with`,
                  ...(blocked !== null && { blockedReason: blocked }),
                };
              })}
            {...form.field('dataset')}
          />
          <SelectField
            label="Train on"
            options={options.targets.map((it) => ({
              value: it.id,
              label:
                it.gpus.length > 0 ? `${it.name} (${it.gpus.join(', ')})` : `${it.name} (no GPU)`,
            }))}
            {...form.field('target')}
          />
          <Load state={settings} loadingLabel="Looking for the ranges that fit this data">
            {() => (
              <Ranges
                ranges={ranges}
                error={form.errors.ranges ?? null}
                onChange={(field, change) =>
                  form.set('ranges', {
                    ...values.ranges,
                    [field]: { ...values.ranges[field], ...change },
                  })
                }
              />
            )}
          </Load>
          <div className="tr-settings">
            <NumberField
              label="Most working time"
              unit="hours"
              hint="Of all trials together. The time in which they wait for the GPU does not count."
              {...form.field('hours')}
            />
            <NumberField
              label="Most money"
              optional
              unit={planned?.plan.currency ?? 'USD'}
              hint="For all trials together. The lower of the two limits counts."
              {...form.field('money')}
            />
            <NumberField
              label="Most trials"
              hint="The first one has the recommended settings. The others are drawn from the ranges."
              {...form.field('trials')}
            />
          </div>
        </Form>
      </Card>
      {planned && (
        <Card>
          <h2 ref={result} tabIndex={-1}>
            Plan
          </h2>
          <PlanOfSearch plan={planned.plan} outdated={outdated} />
          {start.problem && <ErrorState problem={start.problem} compact />}
          <div className="tr-start">
            <Button
              variant="primary"
              icon="play"
              busy={start.busy}
              blockedReason={
                outdated
                  ? 'You changed something. Show the new plan first.'
                  : planned.plan.can_start
                    ? null
                    : 'The plan says what is in the way.'
              }
              onClick={() =>
                void start.run(async () => {
                  const search = await unwrap(
                    engine.POST('/api/v1/training/searches', {
                      body: { choices: planned.choices, confirmed: planned.plan.digest ?? '' },
                    }),
                  );
                  await navigate(`/training/searches/${search.id}`);
                })
              }
            >
              Start the search
            </Button>
          </div>
        </Card>
      )}
    </>
  );
}

function Ranges(props: {
  ranges: readonly RangeInForm[];
  error: string | null;
  onChange: (field: string, change: OwnRange) => void;
}) {
  const id = useId();
  const { ranges, error, onChange } = props;
  if (ranges.length === 0) return <p className="nx-hint">Choose a dataset version first.</p>;
  return (
    <fieldset className="nx-field nx-fieldset" aria-describedby={error ? `${id}-error` : undefined}>
      <legend className="nx-label">Settings to search</legend>
      <div className="nx-hint">
        All other settings are the recommended ones. Fewer settings need fewer trials.
      </div>
      <ul className="tr-ranges">
        {ranges.map((it) => {
          const name = fieldName(it.field);
          const problem = rangeProblem(it);
          return (
            <li key={it.field}>
              <CheckboxField
                label={name}
                hint={`Safe: ${it.safe}`}
                checked={it.on}
                onChange={(on) => onChange(it.field, { on })}
              />
              {it.on && (
                <div className="tr-range">
                  <NumberField
                    label={`${name} from`}
                    value={it.low}
                    onChange={(low) => onChange(it.field, { low })}
                    error={problem}
                    {...(it.unit && { unit: it.unit })}
                  />
                  <NumberField
                    label={`${name} to`}
                    value={it.high}
                    onChange={(high) => onChange(it.field, { high })}
                    {...(it.unit && { unit: it.unit })}
                  />
                </div>
              )}
            </li>
          );
        })}
      </ul>
      {error && (
        <div className="nx-field-error" id={`${id}-error`}>
          <Icon name="stateBad" />
          <span>{error}</span>
        </div>
      )}
    </fieldset>
  );
}

function PlanOfSearch({ plan, outdated }: { plan: SearchPlan; outdated: boolean }) {
  const [problem, ...more] = plan.problems;
  const { trial } = plan;
  const memory = big(trial.memory_bytes);
  const cost = big(plan.limit_micros);
  return (
    <div className="nx-stack">
      {outdated && (
        <Notice tone="warn" title="This plan belongs to your choices from before">
          Show the new plan to see the numbers for the choices you have now.
        </Notice>
      )}
      {problem && (
        <Refusal
          title="This search cannot start"
          rule="A search starts only when it can compare at least two trials inside its limits."
          because={[problem, ...more].map((it) => it.detail).join(' ')}
          nextStep={problem.next_step}
        />
      )}
      {plan.warnings.map((warning) => (
        <Notice key={warning} tone="info">
          {warning}
        </Notice>
      ))}
      <KeyValueList
        items={[
          {
            label: 'It ends at the latest after',
            value: `${formatDuration(plan.limit_seconds)} of working time${
              plan.limited_by === 'money' ? ', because then the money is used up' : ''
            }`,
          },
          {
            label: 'It costs at most',
            value:
              cost === null || plan.currency === null
                ? 'not known, because nobody has entered a price for this GPU'
                : formatMoney(cost, plan.currency),
          },
          {
            label: 'Trials',
            value:
              plan.trials_at_least === null
                ? `at most ${plan.most_trials}`
                : `at most ${plan.most_trials}. The limits are enough for ${plural(plan.trials_at_least, 'long one', 'long ones')}`,
          },
          {
            label: 'The largest trial',
            value: [
              memory === null ? 'memory not known yet' : `${formatMemory(memory)} of memory`,
              timeRange(trial.low_seconds, trial.high_seconds),
              costRange(trial.cost_low_micros, trial.cost_high_micros, trial.currency),
            ]
              .filter((it) => it !== NO_VALUE)
              .join(', '),
          },
        ]}
      />
    </div>
  );
}
