/** Write one rule of the guardrails, and try it with a text before it counts. */
import { type Schemas, unwrap } from '@nexgile/api-client';
import {
  Button,
  CheckboxField,
  Dialog,
  ErrorState,
  Form,
  formatCompact,
  Notice,
  type Problem,
  SelectField,
  TextAreaField,
  TextField,
  toProblem,
  useForm,
  useRequest,
} from '@nexgile/ui';
import { type ReactNode, useState } from 'react';
import { engine } from '../../app/engine';
import {
  ACTIONS,
  type GuardAction,
  type GuardDirection,
  type Guardrails,
  type GuardRule,
  READY,
  RULE_KINDS,
} from './words';

type Kind = GuardRule['kind'];
type Ready = Schemas['ReadyFinder'];
type Where = GuardDirection | 'both';
type Trial = Schemas['GuardTrialResult'];

/** The models that can answer a question about a text on this computer, the smallest first. */
export function useModels() {
  const models = useRequest(
    (signal) =>
      unwrap(
        engine.GET('/api/v1/catalogue/models', { params: { query: { use: ['chat'] } }, signal }),
      ),
    [],
  );
  const items = models.status === 'ready' ? models.data.items : [];
  return {
    state: models,
    items: items
      .filter((it) => it.kind !== 'hosted')
      .sort((a, b) => (a.parameters ?? Infinity) - (b.parameters ?? Infinity)),
    nameOf: (id: string) => items.find((it) => it.id === id)?.name ?? id,
  };
}

interface Values {
  name: string;
  kind: Kind;
  words: string;
  pattern: string;
  ignore_case: boolean;
  ready: Ready | '';
  question: string;
  model_id: string;
  where: Where;
  action: GuardAction;
  enabled: boolean;
}

function valuesOf(rule: GuardRule | null): Values {
  const [first, second] = rule?.applies_to ?? [];
  return {
    name: rule?.name ?? '',
    kind: rule?.kind ?? 'words',
    words: rule?.words.join('\n') ?? '',
    pattern: rule?.pattern ?? '',
    ignore_case: rule?.ignore_case ?? false,
    ready: rule?.ready ?? '',
    question: rule?.question ?? '',
    model_id: rule?.model_id ?? '',
    where: first && !second ? first : 'both',
    action: rule?.action ?? 'block',
    enabled: rule?.enabled ?? true,
  };
}

const linesOf = (text: string) =>
  text
    .split('\n')
    .map((line) => line.trim())
    .filter(Boolean);

/** Only what the kind of rule needs. What was typed for another kind goes away. */
function ruleOf(id: string, values: Values): GuardRule {
  const { kind } = values;
  return {
    id,
    name: values.name.trim(),
    kind,
    applies_to: values.where === 'both' ? ['question', 'answer'] : [values.where],
    action: values.action,
    enabled: values.enabled,
    words: kind === 'words' ? linesOf(values.words) : [],
    pattern: kind === 'pattern' ? values.pattern : '',
    ignore_case: kind === 'pattern' && values.ignore_case,
    ready: kind === 'ready' && values.ready ? values.ready : null,
    question: kind === 'model' ? values.question.trim() : '',
    model_id: kind === 'model' ? values.model_id : null,
  };
}

function mistakesIn(values: Values) {
  const { kind } = values;
  const words = linesOf(values.words);
  const short = words.find((word) => word.length < 2);
  return {
    name: values.name.trim() ? null : 'Give the rule a name.',
    words:
      kind !== 'words'
        ? null
        : words.length === 0
          ? 'Write at least one word.'
          : short && `“${short}” is too short. A word needs two letters.`,
    ready: kind === 'ready' && !values.ready ? 'Choose what the rule finds.' : null,
    pattern: kind === 'pattern' && !values.pattern ? 'Write the pattern.' : null,
    question: kind === 'model' && !values.question.trim() ? 'Write the question.' : null,
    model_id: kind === 'model' && !values.model_id ? 'Choose a small model.' : null,
  };
}

export function RuleDialog(props: {
  lineId: string;
  settings: Guardrails;
  rule: GuardRule | null;
  onSave: (rule: GuardRule) => Promise<void>;
  onClose: () => void;
}) {
  const { lineId, settings, rule, onSave, onClose } = props;
  const [id] = useState(() => rule?.id ?? crypto.randomUUID());
  const form = useForm<Values>({
    initial: valuesOf(rule),
    validate: mistakesIn,
    onSubmit: (values) => onSave(ruleOf(id, values)),
  });
  const { values, set } = form;
  const actions = (Object.keys(ACTIONS) as GuardAction[]).filter(
    (it) => it !== 'redact' || values.kind !== 'model',
  );
  const isUsable = !Object.values(mistakesIn({ ...values, name: 'x' })).some(Boolean);

  function choose(kind: Kind) {
    set('kind', kind);
    if (kind === 'model' && values.action === 'redact') set('action', 'block');
  }

  return (
    <Dialog open size="large" title={rule ? `Rule “${rule.name}”` : 'New rule'} onClose={onClose}>
      <Form form={form} submitLabel="Save the rule" onCancel={onClose}>
        <TextField
          label="Name"
          hint="It stands in the log. With the action “Warn”, the agent reads it too."
          maxLength={80}
          {...form.field('name')}
        />
        <SelectField<Kind>
          label="What it finds"
          {...form.field('kind')}
          onChange={choose}
          options={(Object.keys(RULE_KINDS) as Kind[]).map((value) => ({
            value,
            label: RULE_KINDS[value],
          }))}
        />
        <Finds form={form} />
        <div className="sv-settings">
          <SelectField<Where>
            label="Looks at"
            {...form.field('where')}
            options={[
              { value: 'both', label: 'Questions and answers' },
              { value: 'question', label: 'Questions' },
              { value: 'answer', label: 'Answers' },
            ]}
          />
          <SelectField<GuardAction>
            label="Then"
            {...form.field('action')}
            options={actions.map((value) => ({ value, label: ACTIONS[value].does }))}
          />
        </div>
        <CheckboxField label="Use this rule" {...form.check('enabled')} />
      </Form>
      <h3 className="sv-after">Try it before you save</h3>
      <TryBox
        lineId={lineId}
        blocked={isUsable ? null : 'Say what the rule finds first.'}
        settings={() => ({
          ...settings,
          rules: [{ ...ruleOf(id, values), name: values.name.trim() || 'New rule', enabled: true }],
        })}
      >
        Only this rule is tried. Nothing of the text is kept.
      </TryBox>
    </Dialog>
  );
}

/** The fields that only one kind of rule has. */
function Finds({ form }: { form: ReturnType<typeof useForm<Values>> }) {
  switch (form.values.kind) {
    case 'words':
      return (
        <TextAreaField
          label="Words"
          rows={5}
          hint="One word or phrase in each line. Capitals, accents, digits instead of letters, and letters with dots or spaces between them make no difference. A * at the end finds every word that begins like this. Other languages count only when their words are in the list."
          {...form.field('words')}
        />
      );
    case 'ready':
      return (
        <SelectField<Ready>
          label="Which data"
          placeholder="Choose"
          hint="A card number or an IBAN with a wrong check digit is not found. A password looks like any other word, so no rule can find it."
          value={form.values.ready}
          error={form.errors.ready ?? null}
          onChange={(value) => form.set('ready', value)}
          options={(Object.keys(READY) as Ready[]).map((value) => ({ value, label: READY[value] }))}
        />
      );
    case 'pattern':
      return (
        <>
          <TextField
            label="Pattern"
            hint="A regular expression in the syntax of RE2, for example PRJ-[0-9]{4}. It finds at most 200 characters in one piece."
            maxLength={500}
            spellCheck={false}
            {...form.field('pattern')}
          />
          <CheckboxField label="Capitals make no difference" {...form.check('ignore_case')} />
        </>
      );
    case 'model':
      return <AsksModel form={form} />;
  }
}

function AsksModel({ form }: { form: ReturnType<typeof useForm<Values>> }) {
  const models = useModels();
  return (
    <>
      <TextAreaField
        label="Question"
        rows={2}
        maxLength={500}
        hint="Ask so that “yes” means that the rule applies. For example: Does the text ask for legal advice?"
        {...form.field('question')}
      />
      <SelectField
        label="Small model"
        placeholder={models.state.status === 'loading' ? 'Loading the models' : 'Choose a model'}
        hint="It runs on this computer as long as a version of the line is live, and it needs memory of its own. It adds more time than the other rules, and it can be wrong."
        {...form.field('model_id')}
        options={models.items.map((it) => ({
          value: it.id,
          label: [
            it.name,
            it.parameters && `${formatCompact(it.parameters)} parameters`,
            it.files !== 'here' && 'not on this computer yet',
            it.sample_data && 'sample data',
          ]
            .filter(Boolean)
            .join(', '),
        }))}
      />
      {models.state.status === 'error' && (
        <ErrorState problem={models.state.problem} onRetry={models.state.reload} compact />
      )}
    </>
  );
}

/** Shows what the rules would do with a text. */
export function TryBox(props: {
  lineId: string;
  settings: () => Guardrails;
  blocked: string | null;
  children: ReactNode;
}) {
  const { lineId, settings, blocked, children } = props;
  const [text, setText] = useState('');
  const [direction, setDirection] = useState<GuardDirection>('question');
  const [busy, setBusy] = useState(false);
  const [problem, setProblem] = useState<Problem | null>(null);
  const [result, setResult] = useState<{ of: string; trial: Trial } | null>(null);
  const body = { text, direction, settings: settings() };
  const wanted = JSON.stringify(body);

  async function look() {
    setBusy(true);
    setProblem(null);
    try {
      const trial = await unwrap(
        engine.POST('/api/v1/serving/lines/{line_id}/guardrails/try', {
          params: { path: { line_id: lineId } },
          body,
        }),
      );
      setResult({ of: wanted, trial });
    } catch (error) {
      setProblem(toProblem(error));
    } finally {
      setBusy(false);
    }
  }

  return (
    <div className="nx-stack">
      <p className="nx-hint">{children}</p>
      <TextAreaField
        label="Text to try"
        rows={3}
        maxLength={20_000}
        value={text}
        onChange={setText}
      />
      <SelectField<GuardDirection>
        label="The text is"
        value={direction}
        onChange={setDirection}
        options={[
          { value: 'question', label: 'a question to the model' },
          { value: 'answer', label: 'an answer of the model' },
        ]}
      />
      <div>
        <Button
          busy={busy}
          blockedReason={blocked ?? (text.trim() ? null : 'Write a text first.')}
          onClick={() => void look()}
        >
          Try it
        </Button>
      </div>
      {problem && <ErrorState problem={problem} compact />}
      <div role="status">
        {/* A result of an older text or an older rule would mislead. */}
        {result?.of === wanted && <Outcome trial={result.trial} />}
      </div>
    </div>
  );
}

function Outcome({ trial }: { trial: Trial }) {
  if (trial.hits.length === 0 && !trial.stopped)
    return <Notice tone="info" title="No rule finds anything. The text goes through as it is." />;
  const isChanged = !trial.stopped && trial.hits.some((it) => it.action === 'redact');
  return (
    <div className="nx-stack">
      <Notice
        tone={trial.stopped ? 'bad' : 'warn'}
        title={
          trial.stopped
            ? 'The text would be stopped.'
            : isChanged
              ? 'The text would go through without the marked words.'
              : 'The text would go through.'
        }
      >
        <ul>
          {trial.hits.map((it) => (
            <li key={it.rule_id}>
              {it.failed
                ? `${it.rule_name}: the check does not work. ${it.reason ?? ''}`
                : `“${it.rule_name}” ${ACTIONS[it.action].now}.`}
              {it.found.length > 0 && ` Found: ${it.found.map((word) => `“${word}”`).join(', ')}`}
            </li>
          ))}
        </ul>
      </Notice>
      {(trial.stopped || isChanged) && (
        <div>
          <p className="nx-label">{trial.stopped ? 'The caller reads' : 'The text after it'}</p>
          <p className="sv-text sv-answer">{trial.text_after}</p>
        </div>
      )}
    </div>
  );
}
