/** The forms for the parts of a policy. Each one gives back the whole policy. */
import { unwrap } from '@nexgile/api-client';
import {
  EmptyState,
  Form,
  IconButton,
  Load,
  parseNumber,
  RadioField,
  SelectField,
  TextAreaField,
  TextField,
  useForm,
  useRequest,
} from '@nexgile/ui';
import { engine } from '../../app/engine';
import { ManyField } from './ManyField';
import {
  EVERY_REQUEST,
  type Limit,
  type Match,
  moved,
  newId,
  type Policy,
  type Rule,
  type Sign,
  type Task,
  withPart,
} from './policy';
import { KINDS, type ModelKind } from './words';

export type Editing =
  | { part: 'task'; old: Task | null }
  | { part: 'values' }
  | { part: 'limit'; old: Limit | null }
  | { part: 'sign'; old: Sign | null }
  | { part: 'rule'; old: Rule | null }
  | { part: 'fallback' };

export function titleOf(editing: Editing): string {
  switch (editing.part) {
    case 'values':
      return 'Values that a request can have';
    case 'task':
      return editing.old ? `Task “${editing.old.name}”` : 'Add a task';
    case 'limit':
      return editing.old ? `Hard limit “${editing.old.name}”` : 'Add a hard limit';
    case 'sign':
      return editing.old ? 'Sign for a task' : 'Add a sign for a task';
    case 'rule':
      return editing.old ? `Rule “${editing.old.name}”` : 'Add a rule';
    case 'fallback':
      return 'When a model fails';
  }
}

interface PolicyFormProps {
  policy: Policy;
  onSave: (policy: Policy) => Promise<void>;
  onCancel: () => void;
}

interface FormProps<Part> extends PolicyFormProps {
  old: Part;
  choices: Choices;
}

interface Choices {
  /** The IDs of model lines, without `line:`. */
  lines: Array<{ value: string; label: string }>;
  models: Array<{ value: string; label: string }>;
  agents: Array<{ value: string; label: string }>;
}

const LINE = 'line:';

interface PartFormProps {
  editing: Editing;
  policy: Policy;
  projectId: string | null;
  onSave: (policy: Policy) => Promise<void>;
  onCancel: () => void;
}

export function PartForm(props: PartFormProps) {
  const { editing, policy, onSave, onCancel } = props;
  // These two need nothing from the project, so nothing about it can stop them.
  if (editing.part === 'values') return <ValuesForm {...{ policy, onSave, onCancel }} />;
  if (editing.part === 'fallback') return <FallbackForm {...{ policy, onSave, onCancel }} />;
  return <ChoosingForm {...props} editing={editing} />;
}

type Choosing = Exclude<Editing, { part: 'values' | 'fallback' }>;

function ChoosingForm(props: PartFormProps & { editing: Choosing }) {
  const { editing, policy, projectId, onSave, onCancel } = props;
  const choices = useRequest(
    async (signal): Promise<Choices> => {
      const query = { project_id: projectId ?? '' };
      const [models, agents] = await Promise.all([
        projectId
          ? unwrap(engine.GET('/api/v1/router/choices', { params: { query }, signal }))
          : [],
        unwrap(engine.GET('/api/v1/router/agents', { signal })),
      ]);
      const all = models.map((model) => ({ value: model.model, label: model.name }));
      return {
        models: all,
        lines: models
          .filter((model) => model.model.startsWith(LINE))
          .map((model) => ({ value: model.model.slice(LINE.length), label: model.name })),
        agents: agents.map((view) => ({ value: view.agent.id, label: view.agent.name })),
      };
    },
    [projectId],
  );
  return (
    <Load state={choices} loadingLabel="Loading the models and agents">
      {(ready) => {
        const shared = { policy, choices: ready, onSave, onCancel };
        switch (editing.part) {
          case 'task':
            return <TaskForm {...shared} old={editing.old} />;
          case 'limit':
            return <LimitForm {...shared} old={editing.old} />;
          case 'sign':
            return <SignForm {...shared} old={editing.old} />;
          case 'rule':
            return <RuleForm {...shared} old={editing.old} />;
        }
      }}
    </Load>
  );
}

const NO_LINE = 'none';

function TaskForm({ policy, old, choices, onSave, onCancel }: FormProps<Task | null>) {
  const form = useForm({
    initial: { name: old?.name ?? '', line: old ? (old.line_id ?? NO_LINE) : '' },
    validate: (values) => ({
      name: nameProblem(
        values.name,
        policy.tasks.map((task) => task.name),
        old?.name,
      ),
      line: values.line ? null : 'Choose who tests this task.',
    }),
    onSubmit: ({ name, line }) => {
      const task = { name: name.trim(), line_id: line === NO_LINE ? null : line };
      const tasks = old
        ? policy.tasks.map((one) => (one.name === old.name ? task : one))
        : [...policy.tasks, task];
      return onSave(
        old ? renamed({ ...policy, tasks }, old.name, task.name) : { ...policy, tasks },
      );
    },
  });
  const known = choices.lines.some((line) => line.value === old?.line_id);
  const other = old?.line_id && !known ? [{ value: old.line_id, label: 'Another project' }] : [];
  return (
    <Form form={form} submitLabel="Save in the draft" onCancel={onCancel}>
      <TextField
        label="Name"
        hint="The agent sends this name as the model, or in the header x-nx-task."
        maxLength={100}
        {...form.field('name')}
      />
      <SelectField
        label="Tested by the model line"
        placeholder="Choose a model line"
        hint="Only models that passed the tests of this line can get the task."
        options={[
          ...choices.lines,
          ...other,
          { value: NO_LINE, label: 'No tests: the task stays with the usual model' },
        ]}
        {...form.field('line')}
      />
    </Form>
  );
}

/** A task with a new name keeps its rules, limits and signs. */
function renamed(policy: Policy, from: string, to: string): Policy {
  const inside = <P extends { when: Match }>(part: P): P => ({
    ...part,
    when: { ...part.when, tasks: part.when.tasks.map((name) => (name === from ? to : name)) },
  });
  return {
    ...policy,
    rules: policy.rules.map(inside),
    limits: policy.limits.map(inside),
    task_rules: policy.task_rules.map((sign) =>
      sign.task === from ? { ...sign, task: to } : sign,
    ),
  };
}

const VALUES = ['data_classes', 'regions', 'user_groups'] as const;

function ValuesForm({ policy, onSave, onCancel }: PolicyFormProps) {
  const form = useForm({
    initial: {
      data_classes: policy.data_classes.join('\n'),
      regions: policy.regions.join('\n'),
      user_groups: policy.user_groups.join('\n'),
    },
    onSubmit: (values) => {
      const lists = VALUES.map((name) => [name, wordsOf(values[name])]);
      return onSave({ ...policy, ...Object.fromEntries(lists) });
    },
  });
  return (
    <Form form={form} submitLabel="Save in the draft" onCancel={onCancel}>
      <p>
        Enter one value on each line. When a request says another value or none, each hard limit
        reads it in the strictest way.
      </p>
      <TextAreaField
        label="Data classes"
        optional
        hint="For example personal. The agent sends it in x-nx-data-class."
        {...form.field('data_classes')}
      />
      <TextAreaField
        label="Regions"
        optional
        hint="Where data may be processed, written as at your models. The agent sends it in x-nx-region."
        {...form.field('regions')}
      />
      <TextAreaField
        label="User groups"
        optional
        hint="The agent sends it in x-nx-user-group."
        {...form.field('user_groups')}
      />
    </Form>
  );
}

function LimitForm({ policy, old, choices, onSave, onCancel }: FormProps<Limit | null>) {
  const form = useForm({
    initial: {
      name: old?.name ?? '',
      when: old?.when ?? EVERY_REQUEST,
      place: old?.regions ? 'some' : old ? 'all' : 'some',
      regions: old?.regions ?? [],
      kind: old?.kinds ? 'some' : 'all',
      kinds: old?.kinds ?? [],
    },
    validate: (values) => ({
      name: nameProblem(
        values.name,
        policy.limits.map((limit) => limit.name),
        old?.name,
      ),
      kind:
        values.place === 'all' && values.kind === 'all'
          ? 'Limit the regions, the kinds of model, or both.'
          : null,
    }),
    onSubmit: (values) =>
      onSave({
        ...policy,
        limits: withPart(policy.limits, {
          id: old?.id ?? newId('limit'),
          name: values.name.trim(),
          when: values.when,
          regions: values.place === 'some' ? values.regions : null,
          kinds: values.kind === 'some' ? values.kinds : null,
        }),
      }),
  });
  return (
    <Form form={form} submitLabel="Save in the draft" onCancel={onCancel}>
      <TextField
        label="Name"
        hint="It stands in the decision log when the limit forbids a model."
        maxLength={200}
        {...form.field('name')}
      />
      <MatchFields
        policy={policy}
        agents={choices.agents}
        value={form.values.when}
        onChange={(when) => form.set('when', when)}
      />
      <RadioField
        label="Where may the data be processed?"
        options={[
          { value: 'some', label: 'Only on this computer and in the regions below' },
          { value: 'all', label: 'Everywhere' },
        ]}
        {...form.field('place')}
      />
      {form.values.place === 'some' && (
        <ManyField
          label="Allowed regions"
          hint={
            policy.regions.length > 0
              ? 'None chosen: only this computer.'
              : 'The policy has no regions yet, so only this computer is allowed.'
          }
          options={policy.regions.map(asOption)}
          value={form.values.regions}
          onChange={(regions) => form.set('regions', regions)}
        />
      )}
      <RadioField
        label="Which models may answer?"
        options={[
          { value: 'all', label: 'Every kind' },
          { value: 'some', label: 'Only the kinds below' },
        ]}
        {...form.field('kind')}
      />
      {form.values.kind === 'some' && (
        <ManyField
          label="Allowed kinds"
          options={Object.entries(KINDS).map(([value, label]) => ({ value, label }))}
          value={form.values.kinds}
          onChange={(kinds) => form.set('kinds', kinds as ModelKind[])}
        />
      )}
    </Form>
  );
}

const TOOLS = { any: null, yes: true, no: false } as const;

function SignForm({ policy, old, choices, onSave, onCancel }: FormProps<Sign | null>) {
  const tools = old?.has_tools === true ? 'yes' : old?.has_tools === false ? 'no' : 'any';
  const form = useForm({
    initial: {
      task: old?.task ?? '',
      agents: old?.agents ?? [],
      names: old?.names.join('\n') ?? '',
      tools: tools as keyof typeof TOOLS,
    },
    validate: (values) => ({
      task: values.task ? null : 'Choose a task.',
      tools:
        values.agents.length === 0 && !values.names.trim() && values.tools === 'any'
          ? 'Give at least one sign.'
          : null,
    }),
    onSubmit: (values) =>
      onSave({
        ...policy,
        task_rules: withPart(policy.task_rules, {
          id: old?.id ?? newId('sign'),
          task: values.task,
          agents: values.agents,
          names: wordsOf(values.names),
          has_tools: TOOLS[values.tools],
        }),
      }),
  });
  if (policy.tasks.length === 0) {
    return <EmptyState title="There is no task yet">Add a task to the policy first.</EmptyState>;
  }
  return (
    <Form form={form} submitLabel="Save in the draft" onCancel={onCancel}>
      <p>For agents that do not name their task. All signs below have to fit.</p>
      <SelectField
        label="Task"
        placeholder="Choose a task"
        options={policy.tasks.map((task) => asOption(task.name))}
        {...form.field('task')}
      />
      <ManyField
        label="It comes from one of these agents"
        hint="None chosen: every agent."
        options={choices.agents}
        value={form.values.agents}
        onChange={(agents) => form.set('agents', agents)}
      />
      <TextAreaField
        label="The agent sends one of these model names"
        optional
        hint="One on each line, for example the name of the model that it used before."
        {...form.field('names')}
      />
      <RadioField
        label="Tools"
        inline
        options={[
          { value: 'any', label: 'Does not matter' },
          { value: 'yes', label: 'The request offers tools' },
          { value: 'no', label: 'It offers none' },
        ]}
        {...form.field('tools')}
      />
    </Form>
  );
}

const NO_LAST = 'none';

function RuleForm({ policy, old, choices, onSave, onCancel }: FormProps<Rule | null>) {
  const form = useForm({
    initial: {
      name: old?.name ?? '',
      when: old?.when ?? EVERY_REQUEST,
      models: old?.models ?? [],
      choose: old?.choose ?? 'cheapest',
      last: old?.last ?? NO_LAST,
    },
    validate: (values) => ({
      name: nameProblem(
        values.name,
        policy.rules.map((rule) => rule.name),
        old?.name,
      ),
      choose: values.models.length > 0 ? null : 'Choose at least one model above.',
    }),
    onSubmit: (values) =>
      onSave({
        ...policy,
        rules: withPart(policy.rules, {
          id: old?.id ?? newId('rule'),
          name: values.name.trim(),
          when: values.when,
          models: values.models,
          choose: values.choose,
          last: values.models.includes(values.last) ? values.last : null,
        }),
      }),
  });
  const { models, choose, last } = form.values;
  const nameOf = (model: string) =>
    choices.models.find((choice) => choice.value === model)?.label ?? model;
  return (
    <Form form={form} submitLabel="Save in the draft" onCancel={onCancel}>
      <TextField label="Name" maxLength={200} {...form.field('name')} />
      <MatchFields
        policy={policy}
        agents={choices.agents}
        value={form.values.when}
        onChange={(when) => form.set('when', when)}
      />
      <ManyField
        label="Models"
        hint="A model line stands for its live version. Each model gets only the tasks whose tests it has passed."
        options={choices.models}
        value={models}
        onChange={(next) => form.set('models', next)}
      />
      <RadioField
        label="Which of them answers?"
        options={[
          { value: 'cheapest', label: 'The cheapest one that is allowed and has passed' },
          {
            value: 'in_order',
            label: 'The first one in this order that is allowed and has passed',
          },
        ]}
        {...form.field('choose')}
      />
      {choose === 'in_order' && models.length > 1 && (
        <ol aria-label="Order of the models">
          {models.map((model, index) => (
            <li key={model}>
              {nameOf(model)}{' '}
              <MoveButtons
                name={nameOf(model)}
                index={index}
                count={models.length}
                onMove={(by) => form.set('models', moved(models, index, by))}
              />
            </li>
          ))}
        </ol>
      )}
      {models.length > 1 && (
        <SelectField
          label="Kept for the end"
          hint="This one is only asked when every other model fails, whatever it costs."
          options={[
            { value: NO_LAST, label: 'None of them. The usual model of the agent is the last' },
            ...models.map((model) => ({ value: model, label: nameOf(model) })),
          ]}
          {...form.field('last')}
          value={models.includes(last) ? last : NO_LAST}
        />
      )}
    </Form>
  );
}

const MOST_REPEATS = 5;
const MOST_START_SECONDS = 3600;
const MOST_TOTAL_SECONDS = 7200;

function FallbackForm({ policy, onSave, onCancel }: PolicyFormProps) {
  const old = policy.fallback;
  const form = useForm({
    initial: {
      repeats: String(old.repeats),
      start: String(old.start_seconds),
      total: String(old.total_seconds),
    },
    validate: ({ repeats, start, total }) => {
      const [first, whole] = [parseNumber(start), parseNumber(total)];
      const longer = first !== null && whole !== null && first > whole;
      return {
        repeats: wholeNumberProblem(repeats, 0, MOST_REPEATS),
        start: wholeNumberProblem(start, 1, MOST_START_SECONDS),
        total:
          wholeNumberProblem(total, 1, MOST_TOTAL_SECONDS) ??
          (longer ? 'Give the whole request at least as much time as the start.' : null),
      };
    },
    onSubmit: ({ repeats, start, total }) =>
      onSave({
        ...policy,
        fallback: {
          repeats: parseNumber(repeats) ?? old.repeats,
          start_seconds: parseNumber(start) ?? old.start_seconds,
          total_seconds: parseNumber(total) ?? old.total_seconds,
        },
      }),
  });
  return (
    <Form form={form} submitLabel="Save in the draft" onCancel={onCancel}>
      <TextField
        label="How often to ask the same model again"
        inputMode="numeric"
        hint="Only after errors that can be over in a moment. With 0, the next model is asked at once."
        {...form.field('repeats')}
      />
      <TextField
        label="Time for the start of an answer, in seconds"
        inputMode="numeric"
        hint="After it, the next model gets the request. A model on this computer can need minutes to read a long text."
        {...form.field('start')}
      />
      <TextField
        label="Time for the whole request, in seconds"
        inputMode="numeric"
        hint="With every model that is asked. An agent can ask for less in the header x-nx-time-limit."
        {...form.field('total')}
      />
    </Form>
  );
}

function wholeNumberProblem(text: string, from: number, to: number): string | null {
  const value = parseNumber(text);
  const right = value !== null && Number.isInteger(value) && value >= from && value <= to;
  return right ? null : `Enter a whole number from ${from} to ${to}.`;
}

export function MoveButtons(props: {
  name: string;
  index: number;
  count: number;
  onMove: (by: -1 | 1) => void;
}) {
  const { name, index, count, onMove } = props;
  return (
    <>
      {index > 0 && (
        <IconButton icon="arrowUp" label={`Move “${name}” up`} onClick={() => onMove(-1)} />
      )}
      {index < count - 1 && (
        <IconButton icon="arrowDown" label={`Move “${name}” down`} onClick={() => onMove(1)} />
      )}
    </>
  );
}

function MatchFields(props: {
  policy: Policy;
  agents: Choices['agents'];
  value: Match;
  onChange: (value: Match) => void;
}) {
  const { policy, agents, value, onChange } = props;
  const parts: Array<{ name: keyof Match; label: string; options: Choices['agents'] }> = [
    { name: 'tasks', label: 'Tasks', options: policy.tasks.map((task) => asOption(task.name)) },
    { name: 'agents', label: 'Agents', options: agents },
    { name: 'data_classes', label: 'Data classes', options: policy.data_classes.map(asOption) },
    { name: 'regions', label: 'Regions of the request', options: policy.regions.map(asOption) },
    { name: 'user_groups', label: 'User groups', options: policy.user_groups.map(asOption) },
  ];
  const shown = parts.filter((part) => part.options.length > 0 || value[part.name].length > 0);
  return (
    <>
      <p>It is for requests that fit all of this. With nothing chosen, every value fits.</p>
      {shown.map((part) => (
        <ManyField
          key={part.name}
          label={part.label}
          options={part.options}
          value={value[part.name]}
          onChange={(next) => onChange({ ...value, [part.name]: next })}
        />
      ))}
    </>
  );
}

const asOption = (value: string) => ({ value, label: value });

function wordsOf(text: string): string[] {
  const words = text.split('\n').map((word) => word.trim());
  return [...new Set(words.filter(Boolean))];
}

function nameProblem(name: string, taken: readonly string[], old: string | undefined) {
  const word = name.trim();
  if (!word) return 'Enter a name.';
  return word !== old && taken.includes(word) ? 'This name is taken.' : null;
}
