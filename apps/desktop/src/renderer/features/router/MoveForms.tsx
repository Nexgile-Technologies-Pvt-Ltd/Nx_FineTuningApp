/** The forms to start a move, to take its next step, to hold it and to take it back. */
import { unwrap } from '@nexgile/api-client';
import {
  Button,
  Dialog,
  EmptyState,
  Form,
  Load,
  type Loadable,
  Notice,
  NumberField,
  parseNumber,
  SelectField,
  TextAreaField,
  Toolbar,
  useForm,
  useRequest,
} from '@nexgile/ui';
import { useEffect } from 'react';
import { engine } from '../../app/engine';
import { useDecision } from './Decision';
import { LimitFields } from './LimitFields';
import { type LimitProposal, type LimitRow, limitsOf, rowsOf, wrongLimits } from './limits';
import { ModelHint, namesOf } from './ModelHint';
import type { Choices, Move } from './moves';

const MAX_REASON = 500;
const MAX_STEPS = 10;

function wrongReason(text: string, needed: boolean): string | null {
  if (needed && !text.trim()) return 'Write in one sentence why you do it.';
  return text.trim().length > MAX_REASON ? `Use at most ${MAX_REASON} characters.` : null;
}

// A new move

export function NewMoveDialog(props: { open: boolean; onClose: () => void; onSaved: () => void }) {
  return (
    <Dialog open={props.open} title="Move a task" size="large" onClose={props.onClose}>
      <NewMove {...props} />
    </Dialog>
  );
}

function NewMove(props: { onClose: () => void; onSaved: () => void }) {
  const choices = useRequest(
    (signal) => unwrap(engine.GET('/api/v1/router/rollouts/choices', { signal })),
    [],
  );
  return (
    <Load
      state={choices}
      loadingLabel="Loading the tasks and models"
      isEmpty={(found) => found.tasks.length === 0}
      whenEmpty={
        <EmptyState title="The policy has no task yet">
          Add the task to the policy first, with the model line that tests it.
        </EmptyState>
      }
    >
      {(found) => <NewMoveForm choices={found} {...props} />}
    </Load>
  );
}

interface Row {
  percent: string;
  minutes: string;
  requests: string;
}

function NewMoveForm(props: { choices: Choices; onClose: () => void; onSaved: () => void }) {
  const { tasks, usual_steps: usual } = props.choices;
  const { notice, orWait } = useDecision();
  /** The models that get the task now and are not the new one. */
  const giversOf = (task: string, to: string) =>
    (tasks.find((choice) => choice.task === task)?.now ?? []).filter(
      (model) => model.target_id !== to,
    );
  const several = (values: { task: string; to: string }) =>
    giversOf(values.task, values.to).length > 1;
  const form = useForm({
    initial: {
      task: tasks.find((task) => !task.is_moving)?.task ?? '',
      from: '',
      to: '',
      // The last step is always 100%, so nobody has to write it.
      steps: usual
        .filter((step) => step.percent < 100)
        .map<Row>((step) => ({
          percent: String(step.percent),
          minutes: String(step.min_minutes),
          requests: String(step.min_requests),
        })),
      limits: [] as LimitRow[],
      goesOnAlone: false,
      reason: '',
    },
    validate: (values) => ({
      task: values.task ? null : 'Choose a task.',
      to: values.to ? null : 'Choose the new model.',
      from: several(values) && !values.from ? 'Choose the model that gives the task away.' : null,
      steps: wrongSteps(values.steps),
      limits:
        proposal.status === 'loading'
          ? 'Wait until the limits are worked out.'
          : wrongLimits(values.limits),
      reason: wrongReason(values.reason, true),
    }),
    onSubmit: async (values) => {
      const body = {
        task: values.task,
        to_target_id: values.to,
        from_target_id: several(values) ? values.from : null,
        reason: values.reason.trim(),
        steps: [
          ...values.steps.map((row) => ({
            percent: Number(parseNumber(row.percent)),
            min_minutes: Number(parseNumber(row.minutes)),
            min_requests: Number(parseNumber(row.requests)),
          })),
          { percent: 100, min_minutes: 0, min_requests: 0 },
        ],
        limits: limitsOf(values.limits),
        goes_on_alone: values.goesOnAlone && values.limits.some((row) => row.isOn),
      };
      if (await orWait(unwrap(engine.POST('/api/v1/router/rollouts', { body })))) props.onSaved();
    },
  });
  const { values } = form;
  const chosen = tasks.find((task) => task.task === values.task);
  const now = chosen?.now ?? [];
  const refused = chosen?.models.filter((model) => model.problem !== null) ?? [];
  const { set } = form;
  const proposal: Loadable<LimitProposal | null> = useRequest(
    async (signal) => {
      if (!values.task || !values.to || (several(values) && !values.from)) return null;
      const from = several(values) ? { from_target_id: values.from } : {};
      const query = { task: values.task, to_target_id: values.to, ...from };
      return unwrap(engine.GET('/api/v1/router/rollouts/limits', { params: { query }, signal }));
    },
    [values.task, values.to, values.from],
  );
  const proposed = proposal.status === 'ready' ? proposal.data : null;
  // Other models have other figures, so a new choice brings new limits.
  useEffect(() => set('limits', proposed ? rowsOf(proposed) : []), [proposed, set]);

  function change(index: number, part: Partial<Row>) {
    form.set(
      'steps',
      values.steps.map((row, i) => (i === index ? { ...row, ...part } : row)),
    );
  }

  return (
    <Form form={form} submitLabel="Start the move" onCancel={props.onClose}>
      {notice}
      <SelectField
        label="Task"
        placeholder="Choose a task"
        options={tasks.map((task) => ({
          value: task.task,
          label: task.task,
          ...(task.is_moving ? { blockedReason: 'moves already' } : {}),
        }))}
        hint={now.length > 0 ? `Goes to ${namesOf(now)} now.` : 'No model gets this task now.'}
        {...form.field('task')}
        onChange={(task) => {
          form.set('task', task);
          form.set('to', '');
          form.set('from', '');
        }}
      />
      <SelectField
        label="New model"
        placeholder="Choose a model"
        options={(chosen?.models ?? []).map((model) => ({
          value: model.target_id,
          label: model.name,
          ...(model.problem !== null ? { blockedReason: 'not allowed' } : {}),
        }))}
        hint={<ModelHint refused={refused} />}
        {...form.field('to')}
      />
      {several(values) && (
        <SelectField
          label="Model that gives the task away"
          placeholder="Choose a model"
          options={giversOf(values.task, values.to).map((model) => ({
            value: model.target_id,
            label: model.name,
          }))}
          hint="Several models get this task now. The others keep their part."
          {...form.field('from')}
        />
      )}
      <fieldset className="nx-fieldset">
        <legend className="nx-label">Steps</legend>
        <div className="nx-stack">
          <p className="nx-hint">
            The share is one of conversations, and each one stays with its model. Before a step has
            its minimum time and requests, the next one needs a reason.
          </p>
          {values.steps.map((row, index) => (
            <Toolbar label={`Step ${index + 1}`} key={`step-${index + 1}`}>
              <NumberField
                label={`Share of step ${index + 1}`}
                unit="%"
                value={row.percent}
                onChange={(percent) => change(index, { percent })}
              />
              <NumberField
                label="Minimum time"
                unit="minutes"
                value={row.minutes}
                onChange={(minutes) => change(index, { minutes })}
              />
              <NumberField
                label="Minimum requests"
                value={row.requests}
                onChange={(requests) => change(index, { requests })}
              />
              <Button
                size="small"
                onClick={() =>
                  form.set(
                    'steps',
                    values.steps.filter((_, i) => i !== index),
                  )
                }
              >
                Remove step {index + 1}
              </Button>
            </Toolbar>
          ))}
          <p>Then 100%, and the move is finished.</p>
          <Button
            size="small"
            icon="add"
            blockedReason={
              values.steps.length + 1 >= MAX_STEPS ? 'A plan has 10 steps at most.' : null
            }
            onClick={() =>
              form.set('steps', [...values.steps, { percent: '', minutes: '60', requests: '100' }])
            }
          >
            Add a step
          </Button>
          {form.errors.steps && <Notice tone="bad" title={form.errors.steps} />}
        </div>
      </fieldset>
      <LimitFields
        proposal={proposal}
        rows={values.limits}
        onChange={(rows) => set('limits', rows)}
        goesOnAlone={values.goesOnAlone}
        onGoesOnAlone={(value) => set('goesOnAlone', value)}
        error={form.errors.limits}
      />
      <TextAreaField
        label="Reason"
        hint="It goes into the activity log."
        rows={2}
        {...form.field('reason')}
      />
    </Form>
  );
}

function wrongSteps(rows: Row[]): string | null {
  let before = 0;
  for (const [index, row] of rows.entries()) {
    const percent = parseNumber(row.percent);
    if (percent === null || !Number.isInteger(percent) || percent < 1 || percent > 99) {
      return `Step ${index + 1} needs a whole number from 1 to 99.`;
    }
    if (percent <= before) return `Step ${index + 1} must be larger than the one before.`;
    before = percent;
    for (const text of [row.minutes, row.requests]) {
      const least = parseNumber(text);
      if (least === null || !Number.isInteger(least) || least < 0) {
        return `Step ${index + 1} needs a minimum time and a number of requests, 0 or more.`;
      }
    }
  }
  return null;
}

// What a person does with a move

export type Action = 'next' | 'hold' | 'back';

export function ActionDialog(props: {
  move: Move | null;
  action: Action;
  onClose: () => void;
  onSaved: () => void;
}) {
  const { move, action } = props;
  const titles: Record<Action, string> = {
    next: move?.next_percent === null ? 'End this move now' : 'Take the next step',
    hold: 'Hold this step',
    back: 'Take this move back',
  };
  return (
    <Dialog open={move !== null} title={titles[action]} onClose={props.onClose}>
      {move && action === 'next' && <NextForm {...props} move={move} />}
      {move && action !== 'next' && <ReasonForm {...props} move={move} action={action} />}
    </Dialog>
  );
}

interface FormProps {
  move: Move;
  onClose: () => void;
  onSaved: () => void;
}

function NextForm({ move, onClose, onSaved }: FormProps) {
  const form = useForm({
    initial: { percent: String(move.next_percent ?? ''), reason: '' },
    validate: (values) => ({ reason: wrongReason(values.reason, reasonNeeded(values.percent)) }),
    onSubmit: async (values) => {
      const jumps = values.percent !== '' && Number(values.percent) !== move.next_percent;
      const body = {
        reason: values.reason.trim() || null,
        percent: jumps ? Number(values.percent) : null,
      };
      const params = { path: { rollout_id: move.id } };
      await unwrap(engine.POST('/api/v1/router/rollouts/{rollout_id}/next', { params, body }));
      onSaved();
    },
  });
  const { percent } = form.values;
  const jumps = percent !== '' && Number(percent) !== move.next_percent;
  function reasonNeeded(chosen: string): boolean {
    return Number(chosen) !== move.next_percent || move.needs_reason !== null;
  }
  const last = percent === '' || percent === '100';
  return (
    <Form
      form={form}
      submitLabel={move.next_percent === null ? 'End the move' : `Go to ${percent}%`}
      onCancel={onClose}
    >
      {move.next_percent !== null && (
        <SelectField
          label="Share of the new model"
          options={move.later_percents.map((share, index) => ({
            value: String(share),
            label: index === 0 ? `${share}%, the next step` : `${share}%, a jump`,
          }))}
          {...form.field('percent')}
        />
      )}
      {move.needs_reason && (
        <Notice tone="warn" title={move.needs_reason}>
          You can go on, with a reason.
        </Notice>
      )}
      {last && (
        <Notice tone="info" title={`“${move.to_name}” becomes the usual model for this task.`}>
          A new version becomes the live one of its model line. To go back later, roll the line back
          on the serving screen, or return to the policy from before.
        </Notice>
      )}
      <TextAreaField
        label="Reason"
        optional={!reasonNeeded(percent)}
        hint={jumps ? 'A jump leaves out steps of the plan, so it needs a reason.' : undefined}
        rows={2}
        {...form.field('reason')}
      />
    </Form>
  );
}

function ReasonForm({ move, action, onClose, onSaved }: FormProps & { action: 'hold' | 'back' }) {
  const form = useForm({
    initial: { reason: '' },
    validate: (values) => ({ reason: wrongReason(values.reason, true) }),
    onSubmit: async (values) => {
      const options = {
        params: { path: { rollout_id: move.id } },
        body: { reason: values.reason.trim() },
      };
      await unwrap(
        action === 'hold'
          ? engine.POST('/api/v1/router/rollouts/{rollout_id}/hold', options)
          : engine.POST('/api/v1/router/rollouts/{rollout_id}/back', options),
      );
      onSaved();
    },
  });
  return (
    <Form
      form={form}
      submitLabel={action === 'hold' ? 'Hold this step' : 'Take it back'}
      onCancel={onClose}
    >
      {action === 'hold' ? (
        <p>
          The share stays at {move.percent}%. The next step then needs a reason, so that nobody
          takes it by accident.
        </p>
      ) : (
        <p>
          All new requests of “{move.task}” go to “{move.from_name}” at once. Answers that are under
          way still end where they began. A version that went back needs a new release before it can
          get traffic again.
        </p>
      )}
      <TextAreaField
        label="Reason"
        hint="It goes into the activity log."
        rows={2}
        {...form.field('reason')}
      />
    </Form>
  );
}
