/** The forms to start a shadow, with its costs before the start, and to end it. */
import { unwrap } from '@nexgile/api-client';
import {
  CheckboxField,
  Dialog,
  EmptyState,
  Form,
  formatNumber,
  Load,
  Notice,
  NumberField,
  parseNumber,
  plural,
  SelectField,
  TextAreaField,
  useForm,
  useRequest,
} from '@nexgile/ui';
import { Link } from 'react-router';
import { engine } from '../../app/engine';
import { money } from './prices';
import {
  addsWords,
  doubles,
  type Shadow,
  type ShadowChoices,
  type ShadowEstimate,
} from './shadows';

const MAX_REASON = 500;

function wrongReason(text: string): string | null {
  if (!text.trim()) return 'Write in one sentence why you do it.';
  return text.trim().length > MAX_REASON ? `Use at most ${MAX_REASON} characters.` : null;
}

function wholeFrom1To(most: number, text: string): string | null {
  const value = parseNumber(text);
  return value !== null && Number.isInteger(value) && value >= 1 && value <= most
    ? null
    : `Enter a whole number from 1 to ${most}.`;
}

/** For example “A”, “B” and 5 more. */
function namesOf(models: { name: string }[]): string {
  const [first, second, ...more] = models.map((model) => `“${model.name}”`);
  if (more.length > 0) return `${first}, ${second} and ${more.length} more`;
  return second ? `${first} and ${second}` : (first ?? '');
}

// A new shadow

export function NewShadowDialog(props: {
  open: boolean;
  onClose: () => void;
  onSaved: () => void;
}) {
  return (
    <Dialog open={props.open} title="Start a shadow" size="large" onClose={props.onClose}>
      <NewShadow {...props} />
    </Dialog>
  );
}

function NewShadow(props: { onClose: () => void; onSaved: () => void }) {
  const choices = useRequest(
    (signal) => unwrap(engine.GET('/api/v1/router/shadows/choices', { signal })),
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
      {(found) => <NewShadowForm choices={found} {...props} />}
    </Load>
  );
}

function NewShadowForm(props: {
  choices: ShadowChoices;
  onClose: () => void;
  onSaved: () => void;
}) {
  const { tasks, max_days: maxDays, least_pairs: leastPairs } = props.choices;
  const form = useForm({
    initial: {
      task: tasks.find((task) => !task.has_shadow)?.task ?? '',
      model: '',
      percent: '10',
      days: '7',
      isScored: true,
      limit: '',
      reason: '',
    },
    validate: (values) => ({
      task: values.task ? null : 'Choose a task.',
      model: values.model ? null : 'Choose the model that answers in shadow.',
      percent: wholeFrom1To(100, values.percent),
      days: wholeFrom1To(maxDays, values.days),
      limit:
        needsLimit(values.isScored) && !((parseNumber(values.limit) ?? 0) > 0)
          ? 'Enter an amount above zero.'
          : null,
      reason: wrongReason(values.reason),
    }),
    onSubmit: async (values) => {
      const micros = Math.round((parseNumber(values.limit) ?? 0) * 1_000_000);
      const limit = needsLimit(values.isScored)
        ? { amount_micros: String(micros), currency }
        : null;
      await unwrap(
        engine.POST('/api/v1/router/shadows', {
          body: {
            task: values.task,
            target_id: values.model,
            percent: Number(parseNumber(values.percent)),
            days: Number(parseNumber(values.days)),
            is_scored: isScored(values.isScored),
            reason: values.reason.trim(),
            limit,
          },
        }),
      );
      props.onSaved();
    },
  });
  const { values } = form;
  const chosen = tasks.find((task) => task.task === values.task);
  const refused = chosen?.models.filter((model) => model.problem !== null) ?? [];
  const now = chosen?.now ?? [];
  const share = wholeFrom1To(100, values.percent) === null ? parseNumber(values.percent) : null;
  const estimate = useRequest(
    async (signal) => {
      if (!values.task || !values.model || share === null) return null;
      const query = { task: values.task, target_id: values.model, percent: share };
      return unwrap(engine.GET('/api/v1/router/shadows/estimate', { params: { query }, signal }));
    },
    [values.task, values.model, share],
  );
  const found = estimate.status === 'ready' ? estimate.data : null;
  const currency: string = found?.currency ?? 'USD';
  const canScore = chosen?.scoring_problem === null;

  function isScored(wanted: boolean): boolean {
    return wanted && canScore;
  }
  function needsLimit(wanted: boolean): boolean {
    return isScored(wanted) || found?.is_free !== true;
  }

  return (
    <Form form={form} submitLabel="Start the shadow" onCancel={props.onClose}>
      <SelectField
        label="Task"
        placeholder="Choose a task"
        options={tasks.map((task) => ({
          value: task.task,
          label: task.task,
          ...(task.has_shadow ? { blockedReason: 'has a shadow already' } : {}),
        }))}
        hint={
          now.length > 0
            ? `The real answers come from ${namesOf(now)}, and that does not change.`
            : 'No model gets this task now.'
        }
        {...form.field('task')}
        onChange={(task) => {
          form.set('task', task);
          form.set('model', '');
        }}
      />
      <SelectField
        label="Model in shadow"
        placeholder="Choose a model"
        options={(chosen?.models ?? []).map((model) => ({
          value: model.target_id,
          label: model.name,
          ...(model.problem !== null ? { blockedReason: 'not allowed' } : {}),
        }))}
        hint={
          refused.length > 0 ? (
            <details>
              <summary>
                {plural(refused.length, 'model is', 'models are')} not allowed. See why
              </summary>
              <ul>
                {refused.map((model) => (
                  <li key={model.target_id}>{model.problem}</li>
                ))}
              </ul>
            </details>
          ) : (
            'Only models that passed the tests of this task.'
          )
        }
        {...form.field('model')}
      />
      <NumberField
        label="Share of the requests"
        unit="%"
        hint="The app draws them. The shadow only begins when the agent has its real answer."
        {...form.field('percent')}
      />
      <NumberField label="Ends after" unit="days" {...form.field('days')} />
      <CheckboxField
        label="Score both answers"
        hint={
          canScore
            ? `The frontier model of the model line answers the same request, and a judge compares both answers with that one. From ${leastPairs} pairs on you see which model is better. It costs extra, within the limit below.`
            : `${chosen?.scoring_problem ?? 'Choose a task first.'} ${chosen?.scoring_next_step ?? ''}`
        }
        checked={isScored(values.isScored)}
        onChange={(checked) => form.set('isScored', checked && canScore)}
      />
      {values.model && share !== null && (
        <Load state={estimate} loadingLabel="Working out the costs">
          {(ready) =>
            ready && <Costs found={ready} percent={share} scored={isScored(values.isScored)} />
          }
        </Load>
      )}
      {needsLimit(values.isScored) && (
        <NumberField
          label="Limit"
          unit={currency}
          hint="In all, for the answers and their scores. When too little is left, the shadow ends by itself. Real requests go on."
          {...form.field('limit')}
        />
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

function Costs(props: { found: ShadowEstimate; percent: number; scored: boolean }) {
  const { found, percent, scored } = props;
  const now = found.cost_now_per_day.map(money).join(' + ');
  const hasPrice = found.is_free || found.currency !== null;
  const days = Math.round(found.days);
  return (
    <Notice
      tone={doubles(found) || !hasPrice ? 'warn' : 'info'}
      title={addsWords(found, formatNumber(percent))}
    >
      {!hasPrice && (
        <p>
          Without it no limit can be kept, so the shadow cannot start.{' '}
          <Link to="/router/prices">Enter the price first</Link>
        </p>
      )}
      {doubles(found) && <p>The task then costs about twice as much as now, or more.</p>}
      {found.requests > 0 && (
        <p>
          Estimated from {plural(found.requests, 'request', 'requests')} in the last{' '}
          {days === 1 ? 'day' : `${days} days`}
          {now && `, which cost ${now} a day`}
          {now && found.without_cost > 0 && ', as far as the costs are known'}. That gives about{' '}
          {formatNumber(Math.round(found.shadows_per_day))} answers in shadow a day.
          {found.without_cost > 0 &&
            ` Nobody knows what ${plural(found.without_cost, 'request', 'requests')} cost.`}
        </p>
      )}
      {scored && (
        <p>
          The scores cost extra: for each pair, the frontier model answers once and the judge
          compares twice. Nobody can say before how much that is, so the limit counts for it, too.
        </p>
      )}
    </Notice>
  );
}

// The end

export function StopShadowDialog(props: {
  shadow: Shadow | null;
  onClose: () => void;
  onSaved: () => void;
}) {
  const { shadow } = props;
  return (
    <Dialog open={shadow !== null} title="End this shadow" onClose={props.onClose}>
      {shadow && <StopForm {...props} shadow={shadow} />}
    </Dialog>
  );
}

function StopForm(props: { shadow: Shadow; onClose: () => void; onSaved: () => void }) {
  const { shadow, onClose, onSaved } = props;
  const form = useForm({
    initial: { reason: '' },
    validate: ({ reason }) => ({ reason: wrongReason(reason) }),
    onSubmit: async ({ reason }) => {
      await unwrap(
        engine.POST('/api/v1/router/shadows/{shadow_id}/stop', {
          params: { path: { shadow_id: shadow.id } },
          body: { reason: reason.trim() },
        }),
      );
      onSaved();
    },
  });
  return (
    <Form form={form} submitLabel="End the shadow" onCancel={onClose}>
      <p>
        “{shadow.target_name}” gets no more requests of “{shadow.task}” in shadow. The real answers
        go on as before, and the results stay here.
      </p>
      <TextAreaField
        label="Reason"
        hint="It goes into the activity log."
        rows={2}
        {...form.field('reason')}
      />
    </Form>
  );
}
