import {
  Card,
  CheckboxField,
  ErrorState,
  Form,
  formatDateTime,
  formatNumber,
  KeyValueList,
  LoadingState,
  Notice,
  NumberField,
  parseNumber,
  plural,
  RadioField,
  SelectField,
  TextAreaField,
  TextField,
  useForm,
  useRequest,
} from '@nexgile/ui';
import type { Schemas } from '@nexgile/api-client';
import { useEffect, useState } from 'react';
import { daysProblem } from './CaptureScreen';
import {
  type ImportFile,
  type ImportSettings,
  type ImportTrial,
  startImport,
  tryImport,
} from './requests';
import { LeftOutList, Said, StateLabel } from './words';
import './traces.css';

type Field = Schemas['Field'];
type Unit = Schemas['Unit'];
type Values = Record<Field, string> & {
  unit: Unit;
  yes: string;
  everybody: string;
  days: string;
  localOnly: boolean;
};

const FIELDS: Array<{ field: Field; label: string; hint: string }> = [
  { field: 'input', label: 'Question', hint: 'What went into the model.' },
  { field: 'output', label: 'Answer', hint: 'What came out.' },
  {
    field: 'conversation',
    label: 'Conversation',
    hint: 'Requests with the same value belong together. The app stores a digest of it.',
  },
  {
    field: 'user',
    label: 'Person',
    hint: 'An ID of the person who asked. The app stores a digest of it.',
  },
  { field: 'task', label: 'Task', hint: 'What the request was for, such as “claims”.' },
  { field: 'model', label: 'Model', hint: 'The model that answered.' },
  { field: 'consent', label: 'Consent', hint: 'Says whether the person agreed to storing it.' },
];
const NEEDED: ReadonlySet<Field> = new Set(['input', 'output']);

/** `/metadata/user` is easier to read as `metadata › user`. */
function pathWords(path: string): string {
  return path
    .replace(/^\//, '')
    .split('/')
    .map((step) => step.replaceAll('~1', '/').replaceAll('~0', '~'))
    .join(' › ');
}

function settingsOf(values: Values): ImportSettings {
  const paths = Object.fromEntries(
    FIELDS.filter(({ field }) => values[field]).map(({ field }) => [field, values[field]]),
  );
  return {
    unit: values.unit,
    paths,
    yes_value: values.yes,
    everybody_agreed: values.consent ? '' : values.everybody,
    keep_days: daysProblem(values.days) ? 1 : (parseNumber(values.days) ?? 1),
    local_only: values.localOnly,
  };
}

/** Which field of the file is what, and a look at three entries before anything is stored. */
export function ImportFields(props: {
  file: ImportFile;
  onStarted: () => void;
  onCancel: () => void;
}) {
  const { file, onStarted, onCancel } = props;
  const { proposed } = file;
  const path = (field: Field) => proposed.paths[field] ?? '';
  const form = useForm<Values>({
    initial: {
      unit: proposed.unit,
      input: path('input'),
      output: path('output'),
      conversation: path('conversation'),
      user: path('user'),
      task: path('task'),
      model: path('model'),
      consent: path('consent'),
      yes: proposed.yes_value ?? 'true',
      everybody: '',
      days: String(proposed.keep_days),
      localOnly: proposed.local_only ?? true,
    },
    validate: (values) => ({
      input: values.input ? null : 'Choose the field with the question.',
      output: values.output ? null : 'Choose the field with the answer.',
      yes: values.consent && !values.yes.trim() ? 'Write the value that means yes.' : null,
      everybody:
        !values.consent && !values.everybody.trim()
          ? 'Write down why everybody in this file has agreed, or choose the field for the consent.'
          : null,
      days: daysProblem(values.days),
    }),
    onSubmit: async (values) => {
      await startImport(file.id, settingsOf(values));
      onStarted();
    },
  });
  const { values } = form;
  const options = [
    { value: '', label: 'Not in the file' },
    ...file.paths.map((value) => ({ value, label: pathWords(value) })),
  ];
  return (
    <>
      <Card title={file.file_name}>
        <KeyValueList
          items={[
            { label: 'Written by', value: file.layout },
            {
              label: 'Time',
              value: `${formatDateTime(file.first_at)} to ${formatDateTime(file.last_at)}`,
            },
            { label: 'Calls of a model', value: formatNumber(file.calls) },
            ...(file.skipped > 0
              ? [{ label: 'Without an ID or a time', value: formatNumber(file.skipped) }]
              : []),
          ]}
        />
        <Form form={form} submitLabel="Import the traces" onCancel={onCancel}>
          {file.calls > 0 && file.runs > 0 && (
            <RadioField<Unit>
              label="What counts as one request"
              {...form.field('unit')}
              options={[
                {
                  value: 'calls',
                  label: `Each call of a model (${formatNumber(file.calls)})`,
                  hint: 'An agent often makes several for one question.',
                },
                {
                  value: 'runs',
                  label: `Each run of the agent (${formatNumber(file.runs)})`,
                  hint: 'What went into the agent, and what came out in the end.',
                },
              ]}
            />
          )}
          <div className="traces-fields">
            {FIELDS.map(({ field, label, hint }) => (
              <SelectField
                key={field}
                label={label}
                hint={hint}
                optional={!NEEDED.has(field) && field !== 'consent'}
                options={options}
                {...form.field(field)}
              />
            ))}
          </div>
          {values.consent ? (
            <TextField
              label="Value that means yes"
              hint="Entries with any other value are not stored."
              {...form.field('yes')}
            />
          ) : (
            <TextAreaField
              label="Why everybody in this file has agreed"
              hint="Without consent nothing is stored. It is noted in the activity log with your name."
              maxLength={300}
              {...form.field('everybody')}
            />
          )}
          <NumberField
            label="Delete each trace after"
            unit="days"
            hint="It counts from the day of the request, not from today."
            {...form.field('days')}
          />
          <CheckboxField
            label="Only models in your own systems may read these texts"
            {...form.check('localOnly')}
          />
        </Form>
      </Card>
      <Trial file={file} settings={settingsOf(values)} />
    </>
  );
}

const WAIT_MS = 400;

/** The same value, when it has not changed for a moment. */
function useSettled(value: string): string {
  const [settled, setSettled] = useState(value);
  useEffect(() => {
    const timer = setTimeout(() => setSettled(value), WAIT_MS);
    return () => clearTimeout(timer);
  }, [value]);
  return settled;
}

function Trial({ file, settings }: { file: ImportFile; settings: ImportSettings }) {
  const wanted = useSettled(JSON.stringify(settings));
  const state = useRequest(
    (signal) => tryImport(file.id, JSON.parse(wanted) as ImportSettings, signal),
    [file.id, wanted],
  );
  return (
    <Card title="What this import would do">
      {state.status === 'loading' && <LoadingState label="Reading the file" />}
      {state.status === 'error' && <ErrorState problem={state.problem} onRetry={state.reload} />}
      {state.status === 'ready' && <Result trial={state.data} />}
    </Card>
  );
}

function Result({ trial }: { trial: ImportTrial }) {
  const left = Object.values(trial.left_out).reduce((sum, count) => sum + (count ?? 0), 0);
  return (
    <>
      <p>
        {plural(trial.total - left, 'request', 'requests')} of {formatNumber(trial.total)} can be
        stored.
      </p>
      <LeftOutList counts={trial.left_out} />
      {trial.problem && (
        <Notice tone="warn" title="No examples can be shown">
          {trial.problem}
        </Notice>
      )}
      {trial.examples.map((example) => (
        <section key={example.at} aria-label={`Example of ${formatDateTime(example.at)}`}>
          <p className="nx-hint">
            {formatDateTime(example.at)} <StateLabel state={example.state} />
          </p>
          <ol className="traces-messages">
            {example.messages.map((message, index) => (
              <Said key={`${index}-${message.role}`} message={message} />
            ))}
            {example.answer && <Said message={example.answer} />}
          </ol>
        </section>
      ))}
      {trial.examples.length > 0 && (
        <p className="nx-hint">
          This is how they would be stored, without the personal data that the app finds.
        </p>
      )}
    </>
  );
}
