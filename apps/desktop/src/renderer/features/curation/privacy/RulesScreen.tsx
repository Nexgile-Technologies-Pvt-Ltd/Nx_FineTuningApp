import { type Schemas, unwrap } from '@nexgile/api-client';
import {
  Button,
  Card,
  CheckboxField,
  ErrorState,
  Form,
  Load,
  Notice,
  PageHeader,
  type Problem,
  RadioField,
  SelectField,
  StatusLabel,
  TextAreaField,
  TextField,
  toProblem,
  useForm,
  useRequest,
} from '@nexgile/ui';
import { useState } from 'react';
import { Link } from 'react-router';
import { engine } from '../../../app/engine';
import type { ScreenProps } from '../../../app/feature';
import { NoProject, pathTo, projectOf, Trail } from '../project';
import { FoundText } from './DocumentScreen';
import { ACTIONS, type Action, listOf } from './words';

type RulesInfo = Schemas['PrivacyRulesInfo'];
type Rules = Schemas['PrivacyRulesModel'];
type Pattern = Schemas['PrivacyPattern'];

/** Words are typed one per line. */
interface Words {
  name: string;
  words: string;
  type: string;
}

interface Values {
  actions: Record<string, Action>;
  patterns: Pattern[];
  lists: Words[];
  exceptions: { text: string; type: string }[];
  unsupported: Rules['unsupported_language'];
}

const ACTION_OPTIONS = (Object.keys(ACTIONS) as Action[]).map((value) => ({
  value,
  label: ACTIONS[value].label,
}));

export function RulesScreen(props: ScreenProps) {
  const projectId = projectOf(props);
  const [saved, setSaved] = useState(false);
  const state = useRequest(
    (signal) =>
      unwrap(
        engine.GET('/api/v1/curation/privacy/rules', {
          params: { query: { project_id: projectId ?? '' } },
          signal,
        }),
      ),
    [projectId],
  );
  if (!projectId) return <NoProject />;
  return (
    <div className="nx-stack">
      <PageHeader title="Rules for personal data" trail={<Trail projectId={projectId} />}>
        What the app looks for in every document, and what it does with a find. New rules hold for
        all later steps at once.
      </PageHeader>
      <Load state={state} loadingLabel="Loading the rules">
        {(info) => (
          <Editor
            key={info.number}
            projectId={projectId}
            info={info}
            saved={saved}
            onSaved={() => {
              setSaved(true);
              if (state.status === 'ready') state.reload();
            }}
          />
        )}
      </Load>
    </div>
  );
}

function toValues(info: RulesInfo): Values {
  return {
    actions: Object.fromEntries(info.types.map((row) => [row.type, row.action])),
    patterns: info.rules.patterns ?? [],
    lists: (info.rules.word_lists ?? []).map((list) => ({
      name: list.name,
      words: list.words.join('\n'),
      type: list.type ?? '',
    })),
    exceptions: (info.rules.exceptions ?? []).map((row) => ({
      text: row.text,
      type: row.type ?? '',
    })),
    unsupported: info.rules.unsupported_language,
  };
}

function lines(text: string): string[] {
  return text
    .split('\n')
    .map((line) => line.trim())
    .filter(Boolean);
}

function toRules(values: Values, before: Rules): Rules {
  const own = new Set([
    ...values.patterns.map((row) => `custom:${row.name.trim()}`),
    ...values.lists.map((row) => row.type || `custom:${row.name.trim()}`),
  ]);
  return {
    ...before,
    // An action for a rule that was removed would be refused.
    actions: Object.fromEntries(
      Object.entries(values.actions).filter(
        ([type]) => !type.startsWith('custom:') || own.has(type),
      ),
    ),
    patterns: values.patterns.map((row) => ({ ...row, name: row.name.trim() })),
    word_lists: values.lists.map((row) => ({
      name: row.name.trim(),
      words: lines(row.words),
      type: row.type,
    })),
    exceptions: values.exceptions
      .filter((row) => row.text.trim() !== '')
      .map((row) => ({ text: row.text.trim(), type: row.type || null })),
    unsupported_language: values.unsupported,
  };
}

function Editor(props: {
  projectId: string;
  info: RulesInfo;
  saved: boolean;
  onSaved: () => void;
}) {
  const { projectId, info, saved, onSaved } = props;
  const form = useForm<Values>({
    initial: toValues(info),
    onSubmit: async (values) => {
      await unwrap(
        engine.PUT('/api/v1/curation/privacy/rules', {
          body: {
            project_id: projectId,
            based_on: info.number,
            rules: toRules(values, info.rules),
          },
        }),
      );
      onSaved();
    },
  });
  const { values, set } = form;
  const types = info.types.filter((row) => row.built_in);
  const ownTypes = [
    ...values.patterns.map((row) => row.name.trim()),
    ...values.lists.filter((row) => row.type === '').map((row) => row.name.trim()),
  ].filter((name, index, all) => name !== '' && all.indexOf(name) === index);
  const typeOptions = types.map((row) => ({ value: row.type, label: row.title }));

  function setAction(type: string, action: Action) {
    set('actions', { ...values.actions, [type]: action });
  }

  return (
    <>
      <p className="nx-hint">
        {info.number === 0
          ? 'These are the rules that come with the app. Nobody changed them yet.'
          : `Version ${info.number} of the rules of this project.`}
      </p>
      <Form form={form} submitLabel="Save the rules">
        <Card title="What to do with a find">
          <ul className="cur-plain cur-actions">
            {types.map((row) => (
              <li key={row.type}>
                <SelectField<Action>
                  label={row.title}
                  value={values.actions[row.type] ?? 'label'}
                  onChange={(action) => setAction(row.type, action)}
                  options={ACTION_OPTIONS}
                  {...(row.needs_language
                    ? {
                        hint: `Found in ${listOf(info.supported_languages.map((it) => it.title))}.`,
                      }
                    : {})}
                />
              </li>
            ))}
            {ownTypes.map((name) => (
              <li key={`own-${name}`}>
                <SelectField<Action>
                  label={name}
                  value={values.actions[`custom:${name}`] ?? 'label'}
                  onChange={(action) => setAction(`custom:${name}`, action)}
                  options={ACTION_OPTIONS}
                  hint="Your own rule."
                />
              </li>
            ))}
          </ul>
          <dl className="cur-explain">
            {(Object.keys(ACTIONS) as Action[]).map((action) => (
              <div key={action}>
                <dt>{ACTIONS[action].label}</dt>
                <dd>{ACTIONS[action].hint}</dd>
              </div>
            ))}
          </dl>
        </Card>
        <Card title="Languages without support">
          <RadioField<Rules['unsupported_language']>
            label={`Documents in another language than ${listOf(info.supported_languages.map((it) => it.title))}`}
            value={values.unsupported}
            onChange={(value) => set('unsupported', value)}
            options={[
              { value: 'hold', label: 'Hold them back until a person has read them' },
              {
                value: 'allow',
                label: 'Use them, and mark every passage as not fully checked',
              },
            ]}
          />
        </Card>
        <Patterns patterns={values.patterns} onChange={(rows) => set('patterns', rows)} />
        <Lists
          lists={values.lists}
          typeOptions={typeOptions}
          onChange={(rows) => set('lists', rows)}
        />
        <Exceptions
          rows={values.exceptions}
          typeOptions={typeOptions}
          onChange={(rows) => set('exceptions', rows)}
        />
      </Form>
      {saved && !form.dirty && (
        <Notice
          tone="good"
          title="The rules are saved."
          action={<Link to={pathTo('', projectId)}>Go to the documents</Link>}
        >
          Check the documents again to see what the new rules find.
        </Notice>
      )}
      <Card title="Where the app looks">
        <ul className="cur-plain">
          {info.coverage.map((row) => (
            <li key={row.place}>
              <StatusLabel tone={row.covered ? 'good' : 'warn'}>
                {row.covered ? 'Covered' : 'Not covered'}
              </StatusLabel>{' '}
              <strong>{row.place}.</strong> {row.note}
            </li>
          ))}
        </ul>
      </Card>
    </>
  );
}

function change<Row>(rows: readonly Row[], index: number, part: Partial<Row>): Row[] {
  return rows.map((row, place) => (place === index ? { ...row, ...part } : row));
}

function without<Row>(rows: readonly Row[], index: number): Row[] {
  return rows.filter((_, place) => place !== index);
}

function Patterns(props: { patterns: Pattern[]; onChange: (rows: Pattern[]) => void }) {
  const { patterns, onChange } = props;
  return (
    <Card
      title="Your own patterns"
      actions={
        <Button
          icon="add"
          onClick={() => onChange([...patterns, { name: '', pattern: '', ignore_case: false }])}
        >
          Add a pattern
        </Button>
      }
    >
      <p className="nx-hint">
        For values with a fixed form. For example, KD-[0-9]{'{6}'} finds customer numbers such as
        KD-104711. The patterns use the RE2 syntax.
      </p>
      {patterns.map((row, index) => (
        <fieldset key={index} className="cur-rule">
          <legend>{row.name.trim() || `Pattern ${index + 1}`}</legend>
          <TextField
            label="Name"
            value={row.name}
            maxLength={100}
            onChange={(name) => onChange(change(patterns, index, { name }))}
          />
          <TextField
            label="Pattern"
            value={row.pattern}
            dir="ltr"
            spellCheck={false}
            onChange={(pattern) => onChange(change(patterns, index, { pattern }))}
          />
          <CheckboxField
            label="Small and capital letters are the same"
            checked={row.ignore_case ?? false}
            onChange={(ignore_case) => onChange(change(patterns, index, { ignore_case }))}
          />
          <TryPattern rule={row} />
          <div>
            <Button
              size="small"
              variant="quiet"
              icon="trash"
              aria-label={`Remove ${row.name.trim() || `pattern ${index + 1}`}`}
              onClick={() => onChange(without(patterns, index))}
            >
              Remove
            </Button>
          </div>
        </fieldset>
      ))}
    </Card>
  );
}

function TryPattern({ rule }: { rule: Pattern }) {
  const [sample, setSample] = useState('');
  const [result, setResult] = useState<Schemas['PrivacyPatternResult'] | null>(null);
  const [problem, setProblem] = useState<Problem | null>(null);

  async function tryIt() {
    setProblem(null);
    setResult(null);
    try {
      setResult(
        await unwrap(
          engine.POST('/api/v1/curation/privacy/rules/try', {
            body: { pattern: { ...rule, name: rule.name.trim() || 'value' }, sample },
          }),
        ),
      );
    } catch (error) {
      setProblem(toProblem(error));
    }
  }

  return (
    <div className="cur-try">
      <TextField
        label="Text to try it on"
        optional
        value={sample}
        onChange={setSample}
        onKeyDown={(event) => {
          if (event.key !== 'Enter') return;
          event.preventDefault(); // Enter would save all rules.
          void tryIt();
        }}
      />
      <Button size="small" onClick={() => void tryIt()}>
        Try the pattern
      </Button>
      <div role="status">
        {result && result.count === 0 && 'It finds nothing in this text.'}
        {result && result.count > 0 && <FoundText segments={result.segments} view="original" />}
      </div>
      {problem && <ErrorState problem={problem} compact />}
    </div>
  );
}

type TypeOption = { value: string; label: string };

function Lists(props: {
  lists: Words[];
  typeOptions: TypeOption[];
  onChange: (rows: Words[]) => void;
}) {
  const { lists, typeOptions, onChange } = props;
  return (
    <Card
      title="Your own word lists"
      actions={
        <Button icon="add" onClick={() => onChange([...lists, { name: '', words: '', type: '' }])}>
          Add a word list
        </Button>
      }
    >
      <p className="nx-hint">
        For example the names of all employees. This is the best help against missed names.
      </p>
      {lists.map((row, index) => (
        <fieldset key={index} className="cur-rule">
          <legend>{row.name.trim() || `Word list ${index + 1}`}</legend>
          <TextField
            label="Name"
            value={row.name}
            maxLength={100}
            onChange={(name) => onChange(change(lists, index, { name }))}
          />
          <SelectField
            label="Report a find as"
            value={row.type || 'own'}
            onChange={(type) =>
              onChange(change(lists, index, { type: type === 'own' ? '' : type }))
            }
            options={[{ value: 'own', label: 'A type of its own' }, ...typeOptions]}
          />
          <TextAreaField
            label="Words, one in each line"
            value={row.words}
            rows={6}
            onChange={(words) => onChange(change(lists, index, { words }))}
          />
          <div>
            <Button
              size="small"
              variant="quiet"
              icon="trash"
              aria-label={`Remove ${row.name.trim() || `word list ${index + 1}`}`}
              onClick={() => onChange(without(lists, index))}
            >
              Remove
            </Button>
          </div>
        </fieldset>
      ))}
    </Card>
  );
}

function Exceptions(props: {
  rows: Values['exceptions'];
  typeOptions: TypeOption[];
  onChange: (rows: Values['exceptions']) => void;
}) {
  const { rows, typeOptions, onChange } = props;
  return (
    <Card
      title="Exceptions"
      actions={
        <Button icon="add" onClick={() => onChange([...rows, { text: '', type: '' }])}>
          Add an exception
        </Button>
      }
    >
      <p className="nx-hint">
        A word that looks like personal data and is not, for example a product with the name of a
        person.
      </p>
      {rows.map((row, index) => (
        <div key={index} className="cur-rule cur-rule-line">
          <TextField
            label="Word or value"
            value={row.text}
            onChange={(text) => onChange(change(rows, index, { text }))}
          />
          <SelectField
            label="Not a"
            value={row.type || 'all'}
            onChange={(type) => onChange(change(rows, index, { type: type === 'all' ? '' : type }))}
            options={[{ value: 'all', label: 'Any type' }, ...typeOptions]}
          />
          <div>
            <Button
              size="small"
              variant="quiet"
              icon="trash"
              aria-label={`Remove the exception ${row.text.trim() || index + 1}`}
              onClick={() => onChange(without(rows, index))}
            >
              Remove
            </Button>
          </div>
        </div>
      ))}
    </Card>
  );
}
