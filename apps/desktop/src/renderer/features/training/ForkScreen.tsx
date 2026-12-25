/** Go on from a checkpoint of a run, with other settings. */
import { unwrap } from '@nexgile/api-client';
import {
  Card,
  CheckboxField,
  EmptyState,
  Form,
  formatDateTime,
  formatNumber,
  type FormErrors,
  Load,
  Notice,
  NumberField,
  PageHeader,
  SelectField,
  TextField,
  toProblem,
  useForm,
  useRequest,
} from '@nexgile/ui';
import { useState } from 'react';
import { Link, useNavigate } from 'react-router';
import { engine } from '../../app/engine';
import type { ScreenProps } from '../../app/feature';
import { useUnusual } from './advice';
import { toNumber } from './choices';
import type { ForkOptions, Run } from './data';
import './training.css';

type Checkpoint = ForkOptions['checkpoints'][number];

export interface ForkValues {
  checkpoint: string;
  epochs: string;
  learning_rate: string;
  weight_decay: string;
  dropout: string;
  early_stopping: boolean;
  patience: string;
  min_change: string;
  /** Why it starts although it probably does not fit on the GPU. */
  reason: string;
}

const idOf = (it: Checkpoint) => `${it.stage}/${it.step}`;

const found = (options: ForkOptions, id: string) =>
  options.checkpoints.find((it) => idOf(it) === id);

function settingsOf(options: ForkOptions, id: string) {
  const settings = options.stages[found(options, id)?.stage ?? 0];
  return {
    epochs: String(settings?.epochs ?? ''),
    learning_rate: String(settings?.learning_rate ?? ''),
    weight_decay: String(settings?.weight_decay ?? ''),
  };
}

export function startOfFork(options: ForkOptions): ForkValues {
  const newest = options.checkpoints[0];
  const best = options.checkpoints.find((it) => it.best && it.stage === newest?.stage);
  const first = best ?? newest;
  const checkpoint = first ? idOf(first) : '';
  return {
    checkpoint,
    ...settingsOf(options, checkpoint),
    dropout: String(options.dropout * 100),
    early_stopping: options.validation.early_stopping,
    patience: String(options.validation.patience),
    min_change: String(options.validation.min_change),
    reason: '',
  };
}

const LIMITS = {
  epochs: [0.01, 1000],
  learning_rate: [1e-9, 1],
  weight_decay: [0, 1],
  dropout: [0, 99],
  patience: [1, 1000],
  min_change: [0, 100],
} as const;

export function problemsOfFork(values: ForkValues): FormErrors<ForkValues> {
  const errors: FormErrors<ForkValues> = {};
  if (!values.checkpoint) errors.checkpoint = 'Choose a checkpoint.';
  for (const [name, [min, max]] of Object.entries(LIMITS)) {
    const key = name as keyof typeof LIMITS;
    const value = toNumber(values[key]);
    const whole = key === 'patience';
    if (value === null || value < min || value > max || (whole && !Number.isInteger(value)))
      errors[key] = `Enter a ${whole ? 'whole ' : ''}number from ${min} to ${max}.`;
  }
  return errors;
}

/** Only what is not as before. The names are those of the run file. */
export function changesOf(values: ForkValues, options: ForkOptions): Record<string, unknown> {
  const stage = found(options, values.checkpoint)?.stage ?? 0;
  const settings = options.stages[stage];
  const dropout = Number(((toNumber(values.dropout) ?? 0) / 100).toPrecision(12));
  const now: [string, unknown, unknown][] = [
    [`stages[${stage}].settings.epochs`, settings?.epochs, toNumber(values.epochs)],
    [
      `stages[${stage}].settings.learning_rate`,
      settings?.learning_rate,
      toNumber(values.learning_rate),
    ],
    [
      `stages[${stage}].settings.weight_decay`,
      settings?.weight_decay,
      toNumber(values.weight_decay),
    ],
    ['adapter.dropout', options.dropout, dropout],
    ['validation.early_stopping', options.validation.early_stopping, values.early_stopping],
    ['validation.patience', options.validation.patience, toNumber(values.patience)],
    ['validation.min_change', options.validation.min_change, toNumber(values.min_change)],
  ];
  return Object.fromEntries(
    now.filter(([, old, value]) => old !== value).map(([n, , v]) => [n, v]),
  );
}

function words(it: Checkpoint, stages: number): string {
  const part = stages > 1 ? `Part ${it.stage + 1}, step` : 'Step';
  const loss =
    it.validation_loss === null
      ? ''
      : `, validation loss ${formatNumber(it.validation_loss, { maximumFractionDigits: 4 })}`;
  return `${part} ${formatNumber(it.step)}${loss}${it.best ? ', the best one' : ''}, saved ${formatDateTime(it.saved_at)}`;
}

function ForkForm({ run, options }: { run: Run; options: ForkOptions }) {
  const navigate = useNavigate();
  const [tooLarge, setTooLarge] = useState(false);
  const unusual = useUnusual();
  const form = useForm<ForkValues>({
    initial: startOfFork(options),
    validate: problemsOfFork,
    onSubmit: async (values) => {
      const chosen = found(options, values.checkpoint);
      if (!chosen) return;
      const reason = values.reason.trim();
      try {
        const fork = await unwrap(
          engine.POST('/api/v1/training/runs/{run_id}/fork', {
            params: { path: { run_id: run.id } },
            body: {
              stage: chosen.stage,
              step: chosen.step,
              changes: changesOf(values, options),
              confirmed_unusual: unusual.confirmed,
              ...(tooLarge && reason && { override_reason: reason }),
            },
          }),
        );
        await navigate(`/training/runs/${fork.id}`);
      } catch (error) {
        setTooLarge(toProblem(error).code === 'compute.does_not_fit');
        unusual.notice(error);
        throw error;
      }
    },
  });
  return (
    <Card title="Where to begin, and what to change">
      <Form form={form} submitLabel="Start the fork">
        <SelectField
          label="Go on from"
          hint="A run keeps its newest checkpoints and the best one."
          options={options.checkpoints.map((it) => ({
            value: idOf(it),
            label: words(it, options.stages.length),
          }))}
          {...form.field('checkpoint')}
          onChange={(value) => {
            form.set('checkpoint', value);
            const now = settingsOf(options, value);
            if (found(options, value)?.stage !== found(options, form.values.checkpoint)?.stage)
              for (const name of ['epochs', 'learning_rate', 'weight_decay'] as const)
                form.set(name, now[name]);
          }}
        />
        <div className="tr-settings">
          <NumberField
            label="Epochs"
            hint="Of the whole run, with those that are done."
            {...form.field('epochs')}
          />
          <NumberField
            label="Learning rate"
            hint="How large each step is, for example 2e-4."
            {...form.field('learning_rate')}
          />
          <NumberField
            label="Weight decay"
            hint="Pulls the weights of the adapter towards 0."
            {...form.field('weight_decay')}
          />
          <NumberField
            label="Dropout"
            unit="%"
            hint="Leaves out parts by chance, against learning by heart."
            {...form.field('dropout')}
          />
        </div>
        <CheckboxField
          label="Stop early"
          hint="Ends the run when the validation loss does not get lower any more."
          {...form.check('early_stopping')}
        />
        {form.values.early_stopping && (
          <div className="tr-settings">
            <NumberField
              label="Checks without a lower loss before it stops"
              {...form.field('patience')}
            />
            <NumberField
              label="Smallest improvement that counts"
              hint="With 0, each lower loss counts."
              {...form.field('min_change')}
            />
          </div>
        )}
        <Notice tone="info">
          The base model, the rank, the dataset, the batch size and the seed stay as they are,
          because the checkpoint was made with them. To change one of them, start a new training.
        </Notice>
        {unusual.question}
        {tooLarge && (
          <TextField
            label="Start it anyway, because"
            hint="The reason goes into the activity log."
            maxLength={300}
            {...form.field('reason')}
          />
        )}
      </Form>
    </Card>
  );
}

export function ForkScreen({ params }: ScreenProps) {
  const id = params.id ?? '';
  const loaded = useRequest(
    async (signal) => {
      const path = { params: { path: { run_id: id } }, signal };
      const [run, options] = await Promise.all([
        unwrap(engine.GET('/api/v1/training/runs/{run_id}', path)),
        unwrap(engine.GET('/api/v1/training/runs/{run_id}/checkpoints', path)),
      ]);
      return { run, options };
    },
    [id],
  );
  return (
    <div className="nx-stack">
      <PageHeader
        title="Fork a run"
        trail={
          <Link to={`/training/runs/${id}`}>
            {loaded.status === 'ready' ? loaded.data.run.name : 'Training run'}
          </Link>
        }
      >
        Start a new run that goes on from a checkpoint of this one, with other settings. The first
        run stays as it is.
      </PageHeader>
      <Load
        state={loaded}
        loadingLabel="Loading the checkpoints"
        isEmpty={(data) => data.options.checkpoints.length === 0}
        whenEmpty={
          <EmptyState title="This run has no checkpoint">
            It ended before it saved one, or its files are gone. Repeat the run to begin again.
          </EmptyState>
        }
      >
        {(data) => <ForkForm run={data.run} options={data.options} />}
      </Load>
    </div>
  );
}
