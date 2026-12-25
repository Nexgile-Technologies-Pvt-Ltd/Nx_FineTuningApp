/** The guardrails of a model line: rules for what goes in and for what comes out (SRV-7). */
import { unwrap } from '@nexgile/api-client';
import {
  announce,
  Button,
  Card,
  ConfirmDialog,
  DataTable,
  EmptyState,
  ErrorState,
  Form,
  formatDateTime,
  formatNumber,
  Load,
  Notice,
  PageHeader,
  type Problem,
  RadioField,
  StatusLabel,
  TextAreaField,
  toProblem,
  useForm,
  useRequest,
} from '@nexgile/ui';
import { useCallback, useEffect, useState } from 'react';
import { Link } from 'react-router';
import { engine } from '../../app/engine';
import type { ScreenProps } from '../../app/feature';
import './chat.css';
import { GuardrailActivity } from './GuardrailActivity';
import { RuleDialog, TryBox, useModels } from './GuardrailRules';
import {
  ACTIONS,
  type Guardrails,
  type GuardRule,
  type LineGuardrails,
  MODES,
  placesOf,
  READY,
  RULE_KINDS,
  STATES,
} from './words';

const LOOK_MS = { moving: 2_000, quiet: 15_000 };

export function GuardrailsScreen({ params }: ScreenProps) {
  const lineId = params['lineId'] ?? '';
  const found = useRequest(
    (signal) =>
      unwrap(
        engine.GET('/api/v1/serving/lines/{line_id}/guardrails', {
          params: { path: { line_id: lineId } },
          signal,
        }),
      ),
    [lineId],
  );
  const { reload } = found;
  const isMoving =
    found.status === 'ready' && found.data.small_models.some((it) => it.state === 'starting');
  useEffect(() => {
    const timer = setInterval(reload, isMoving ? LOOK_MS.moving : LOOK_MS.quiet);
    return () => clearInterval(timer);
  }, [isMoving, reload]);

  return (
    <div className="nx-stack">
      <PageHeader
        title={found.status === 'ready' ? `Guardrails: ${found.data.line_name}` : 'Guardrails'}
        trail={<Link to={`/serving/live/${lineId}`}>Live version</Link>}
      >
        Rules check each question to the live version and each answer of it, also while the answer
        is still being written.
      </PageHeader>
      <Load state={found} loadingLabel="Loading the guardrails">
        {(data) => <Rules key={data.line_id} newest={data} onChanged={reload} />}
      </Load>
    </div>
  );
}

type Save = (settings: Guardrails) => Promise<void>;

function Rules({ newest, onChanged }: { newest: LineGuardrails; onChanged: () => void }) {
  // The settings that this person sees. A look at the engine never changes them under their hands.
  const [seen, setSeen] = useState(newest);
  const [round, setRound] = useState(0);
  const { line_id: lineId } = newest;
  const { settings } = seen;

  const save: Save = useCallback(
    async (changed) => {
      const answer = await unwrap(
        engine.PUT('/api/v1/serving/lines/{line_id}/guardrails', {
          params: { path: { line_id: lineId } },
          body: { settings: changed, revision: seen.revision },
        }),
      );
      setSeen(answer);
      onChanged();
    },
    [lineId, seen.revision, onChanged],
  );

  return (
    <>
      {newest.revision > seen.revision && (
        <Notice
          tone="warn"
          title={`${newest.changed_by ?? 'Somebody else'} has changed these guardrails.`}
          action={
            <Button
              onClick={() => {
                setSeen(newest);
                setRound((it) => it + 1);
              }}
            >
              Show the new ones
            </Button>
          }
        >
          Your own changes that are not saved go away then.
        </Notice>
      )}
      <Now line={{ ...newest, settings, revision: seen.revision }} />
      <RuleList lineId={lineId} settings={settings} save={save} />
      <HowTheyWork key={round} settings={settings} save={save} />
      <Card title="Try a text">
        <TryBox lineId={lineId} settings={() => settings} blocked={noRules(settings)}>
          This works as if the guardrails were on. Nothing of the text is kept.
        </TryBox>
      </Card>
      <GuardrailActivity lineId={lineId} />
    </>
  );
}

const noRules = (settings: Guardrails) =>
  settings.rules.some((it) => it.enabled) ? null : 'Add a rule first.';

/** What the guardrails do at this moment, and what does not work. */
function Now({ line }: { line: LineGuardrails }) {
  const { settings, small_models: models } = line;
  const { nameOf } = useModels();
  const active = settings.rules.filter((it) => it.enabled).length;
  const mode = MODES[settings.mode];
  const broken = models.filter((it) => it.state === 'failed');
  const loading = models.filter((it) => it.state === 'starting');
  const effect =
    settings.when_check_fails === 'closed'
      ? 'Until it runs, every request that needs this check is stopped.'
      : 'Until it runs, texts go through without this check.';
  return (
    <Card title="Now">
      <p>
        <StatusLabel tone={active || settings.mode === 'off' ? mode.tone : 'warn'}>
          {mode.word}
        </StatusLabel>{' '}
        {mode.hint}{' '}
        {settings.mode !== 'off' && active === 0 && 'There is no rule yet, so nothing is checked. '}
        {!line.is_live &&
          'No version of this model line answers real users. The rules count from the first one on.'}
      </p>
      {line.changed_at && (
        <p className="nx-hint">
          Last change: {formatDateTime(line.changed_at)}
          {line.changed_by && `, by ${line.changed_by}`}.
        </p>
      )}
      {broken.map((it) => (
        <Notice
          key={it.model_id}
          tone={settings.mode === 'on' ? 'bad' : 'warn'}
          title={`The small model ${nameOf(it.model_id)} does not run. ${it.reason ?? ''}`}
        >
          {settings.mode === 'on' && effect} {it.next_step}
        </Notice>
      ))}
      {loading.map((it) => (
        <Notice
          key={it.model_id}
          tone="info"
          title={`The small model ${nameOf(it.model_id)} is loading.`}
        >
          {settings.mode === 'on' && effect} {it.step}
        </Notice>
      ))}
      {models
        .filter((it) => it.state === 'ready')
        .map((it) => (
          <p key={it.model_id}>
            Small model {nameOf(it.model_id)}:{' '}
            <StatusLabel tone={STATES.ready.tone}>{STATES.ready.word}</StatusLabel>
          </p>
        ))}
    </Card>
  );
}

function RuleList(props: { lineId: string; settings: Guardrails; save: Save }) {
  const { lineId, settings, save } = props;
  const { nameOf } = useModels();
  const [open, setOpen] = useState<GuardRule | 'new' | null>(null);
  const [leaving, setLeaving] = useState<GuardRule | null>(null);
  const [problem, setProblem] = useState<Problem | null>(null);

  async function put(rule: GuardRule) {
    const isKnown = settings.rules.some((it) => it.id === rule.id);
    const rules = isKnown
      ? settings.rules.map((it) => (it.id === rule.id ? rule : it))
      : [...settings.rules, rule];
    await save({ ...settings, rules });
    announce(`The rule “${rule.name}” is saved.`);
    setOpen(null);
  }

  async function remove(rule: GuardRule) {
    setProblem(null);
    try {
      await save({ ...settings, rules: settings.rules.filter((it) => it.id !== rule.id) });
      announce(`The rule “${rule.name}” is gone.`);
    } catch (error) {
      setProblem(toProblem(error));
    }
    setLeaving(null);
  }

  return (
    <Card
      title="Rules"
      actions={
        <Button icon="add" variant="primary" onClick={() => setOpen('new')}>
          Add a rule
        </Button>
      }
    >
      {problem && <ErrorState problem={problem} compact />}
      <DataTable
        label="Rules"
        layout="fit"
        rows={settings.rules}
        rowId={(it) => it.id}
        whenEmpty={
          <EmptyState title="No rules yet">
            A rule finds words, a pattern, personal data, or what a small model says yes to. Add the
            first one, and look at it in the mode “Test” before you switch the guardrails on.
          </EmptyState>
        }
        columns={[
          {
            id: 'name',
            header: 'Rule',
            grow: 2,
            cell: (it) => (
              <>
                <div>{it.name}</div>
                {!it.enabled && <StatusLabel tone="quiet">Switched off</StatusLabel>}
              </>
            ),
          },
          {
            id: 'finds',
            header: 'Finds',
            grow: 2,
            cell: (it) => (
              <>
                <div>{RULE_KINDS[it.kind]}</div>
                <div className="nx-hint sv-text">{summaryOf(it, nameOf)}</div>
              </>
            ),
          },
          { id: 'where', header: 'Looks at', cell: placesOf },
          { id: 'action', header: 'Then', cell: (it) => ACTIONS[it.action].does },
          {
            id: 'do',
            header: 'Change',
            minWidth: 10,
            cell: (it) => (
              <div className="sv-foot">
                <Button size="small" aria-label={`Edit “${it.name}”`} onClick={() => setOpen(it)}>
                  Edit
                </Button>
                <Button
                  size="small"
                  variant="quiet"
                  aria-label={`Remove “${it.name}”`}
                  onClick={() => setLeaving(it)}
                >
                  Remove
                </Button>
              </div>
            ),
          },
        ]}
      />
      {open && (
        <RuleDialog
          lineId={lineId}
          settings={settings}
          rule={open === 'new' ? null : open}
          onSave={put}
          onClose={() => setOpen(null)}
        />
      )}
      <ConfirmDialog
        open={leaving !== null}
        title={`Remove the rule “${leaving?.name}”?`}
        confirmLabel="Remove it"
        cancelLabel="Keep it"
        onConfirm={() => (leaving ? remove(leaving) : undefined)}
        onClose={() => setLeaving(null)}
      >
        It stops counting with the next request. What it did so far stays in the list below.
      </ConfirmDialog>
    </Card>
  );
}

function summaryOf(rule: GuardRule, nameOf: (id: string) => string): string {
  switch (rule.kind) {
    case 'words': {
      const more = rule.words.length - 3;
      return `${rule.words.slice(0, 3).join(', ')}${more > 0 ? ` and ${formatNumber(more)} more` : ''}`;
    }
    case 'pattern':
      return rule.pattern;
    case 'ready':
      return rule.ready ? READY[rule.ready] : '';
    case 'model':
      return `${rule.question} (${nameOf(rule.model_id ?? '')})`;
  }
}

function HowTheyWork({ settings, save }: { settings: Guardrails; save: Save }) {
  const { mode, when_check_fails, message } = settings;
  const form = useForm({
    initial: { mode, when_check_fails, message },
    validate: (values) => ({
      message: values.message.trim() ? null : 'Write what the caller reads.',
    }),
    onSubmit: async (values) => {
      await save({ ...settings, ...values, message: values.message.trim() });
      announce('The guardrails are saved.');
    },
  });
  return (
    <Card title="How they work">
      <Form form={form} submitLabel="Save">
        <RadioField<Guardrails['mode']>
          label="Mode"
          {...form.field('mode')}
          options={(['off', 'test', 'on'] as const).map((value) => ({
            value,
            label: MODES[value].word,
            hint: MODES[value].hint,
          }))}
        />
        <RadioField<Guardrails['when_check_fails']>
          label="When a check does not work"
          hint="For example, because a small model has stopped."
          {...form.field('when_check_fails')}
          options={[
            {
              value: 'closed',
              label: 'Stop the text',
              hint: 'Nothing goes through unchecked. This counts for rules that stop or remove.',
            },
            {
              value: 'open',
              label: 'Let the text through',
              hint: 'The list below says that nobody has checked it.',
            },
          ]}
        />
        <TextAreaField
          label="What the caller reads when something was stopped"
          hint="It never says which rule or which words it was. The list below names the rule."
          rows={2}
          maxLength={500}
          {...form.field('message')}
        />
      </Form>
    </Card>
  );
}
