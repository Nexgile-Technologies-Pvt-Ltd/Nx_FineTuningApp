/** The forms for conversations and hard cases. Each one gives back the whole policy. */
import {
  CheckboxField,
  Form,
  NumberField,
  parseNumber,
  SelectField,
  TextField,
  useForm,
} from '@nexgile/ui';
import { ManyField } from './ManyField';
import { type AnswerCheck, type HardCase, newId, withPart } from './policy';
import {
  asOption,
  type FormProps,
  nameProblem,
  type PolicyFormProps,
  wholeNumberProblem,
} from './policyFields';

const CHECKS: Array<{ value: AnswerCheck; label: string }> = [
  { value: 'empty', label: 'It is empty' },
  { value: 'cut_off', label: 'It is cut off, because it was too long' },
  { value: 'not_json', label: 'It is not the JSON that the agent asked for' },
  { value: 'tool_call', label: 'It calls a tool in a wrong way, or not when it has to' },
];

const USUAL_WARNING = 20;

export function HardCaseForm(props: FormProps<HardCase | null>) {
  const { policy, old, choices, onSave, onCancel } = props;
  const least = old?.least_confidence ?? null;
  const form = useForm({
    initial: {
      name: old?.name ?? '',
      tasks: old?.tasks ?? [],
      model: old?.model ?? '',
      least: least === null ? '' : String(Math.round(least * 1000) / 10),
      checks: old?.checks ?? [],
      unfamiliar: old?.unfamiliar ?? false,
      warn: String(old?.warn_above_percent ?? USUAL_WARNING),
    },
    validate: (values) => {
      const share = parseNumber(values.least);
      const hasSign = values.least.trim() || values.checks.length > 0 || values.unfamiliar;
      return {
        name: nameProblem(
          values.name,
          policy.hard_cases.map((hard) => hard.name),
          old?.name,
        ),
        model: values.model ? null : 'Choose the stronger model.',
        least: values.least.trim()
          ? share !== null && share > 0 && share < 100
            ? null
            : 'Enter a number above 0 and below 100, or leave it empty.'
          : hasSign
            ? null
            : 'Give at least one sign: this one, or one of those below.',
        warn: wholeNumberProblem(values.warn, 1, 100),
      };
    },
    onSubmit: (values) => {
      const share = values.least.trim() ? parseNumber(values.least) : null;
      return onSave({
        ...policy,
        hard_cases: withPart(policy.hard_cases, {
          id: old?.id ?? newId('hard'),
          name: values.name.trim(),
          tasks: values.tasks,
          model: values.model,
          least_confidence: share === null ? null : share / 100,
          checks: CHECKS.map((check) => check.value).filter((one) => values.checks.includes(one)),
          unfamiliar: values.unfamiliar,
          warn_above_percent: parseNumber(values.warn) ?? USUAL_WARNING,
        }),
      });
    },
  });
  const isKnown = choices.models.some((choice) => choice.value === old?.model);
  const other = old && !isKnown ? [{ value: old.model, label: 'A model of another project' }] : [];
  return (
    <Form form={form} submitLabel="Save in the draft" onCancel={onCancel}>
      <TextField label="Name" maxLength={200} {...form.field('name')} />
      {(policy.tasks.length > 0 || form.values.tasks.length > 0) && (
        <ManyField
          label="Tasks"
          hint="None chosen: every request."
          options={policy.tasks.map((task) => asOption(task.name))}
          value={form.values.tasks}
          onChange={(tasks) => form.set('tasks', tasks)}
        />
      )}
      <SelectField
        label="Stronger model"
        placeholder="Choose a model"
        hint="The hard limits, the tests and the budgets count for it, too."
        options={[...choices.models, ...other]}
        {...form.field('model')}
      />
      <NumberField
        label="Ask it when the first model is less sure of its answer than this"
        unit="%"
        optional
        hint="60 is a start. Look at the tab “Hard cases” to see if this value says anything about the right and wrong answers of your model. Many services do not give it."
        {...form.field('least')}
      />
      <ManyField
        label="Ask it when something is wrong with the answer"
        options={CHECKS}
        value={form.values.checks}
        onChange={(checks) => form.set('checks', checks as AnswerCheck[])}
      />
      <CheckboxField
        label="Ask it at once when a question is unlike the training data"
        hint="Only for our own tuned models. The app looks at the words in their training data."
        {...form.check('unfamiliar')}
      />
      <NumberField
        label="Warn when more than this share of the requests goes up"
        unit="%"
        hint="Each hard case costs both answers."
        {...form.field('warn')}
      />
    </Form>
  );
}

const MOST_MINUTES = 1440;

export function ConversationForm({ policy, onSave, onCancel }: PolicyFormProps) {
  const form = useForm({
    initial: { minutes: String(policy.conversation_minutes) },
    validate: ({ minutes }) => ({ minutes: wholeNumberProblem(minutes, 0, MOST_MINUTES) }),
    onSubmit: ({ minutes }) =>
      onSave({
        ...policy,
        conversation_minutes: parseNumber(minutes) ?? policy.conversation_minutes,
      }),
  });
  return (
    <Form form={form} submitLabel="Save in the draft" onCancel={onCancel}>
      <NumberField
        label="A conversation keeps its model for this time after its last question"
        unit="minutes"
        hint="With 0, each question gets its model on its own. That can change the tone in the middle of a conversation."
        {...form.field('minutes')}
      />
    </Form>
  );
}
