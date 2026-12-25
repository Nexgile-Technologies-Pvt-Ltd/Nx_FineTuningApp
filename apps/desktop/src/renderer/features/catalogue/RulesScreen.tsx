/** Rules that allow or block models, and which model lines a change affects (CAT-2). */
import { unwrap } from '@nexgile/api-client';
import {
  Button,
  Card,
  ConfirmDialog,
  DataTable,
  Dialog,
  EmptyState,
  ErrorState,
  Form,
  Load,
  Notice,
  PageHeader,
  plural,
  type Problem,
  RadioField,
  SelectField,
  StatusLabel,
  TextField,
  toProblem,
  useForm,
  useRequest,
} from '@nexgile/ui';
import { useEffect, useState } from 'react';
import { Link } from 'react-router';
import { engine } from '../../app/engine';
import type { ScreenProps } from '../../app/feature';
import {
  countryName,
  FIELDS,
  type NewRule,
  PURPOSES,
  type Rule,
  type RuleChange,
  type RuleField,
  type ScopeKind,
} from './words';

const SCOPES: Record<ScopeKind, string> = {
  workspace: 'Whole workspace',
  business_unit: 'Business unit',
  project: 'Project',
  line: 'Model line',
};

function valueWords(rule: Pick<Rule, 'field' | 'value'>): string {
  return rule.field === 'origin' ? countryName(rule.value) : rule.value;
}

function ruleWords(rule: Pick<Rule, 'effect' | 'field' | 'value'>): string {
  const verb = rule.effect === 'block' ? 'Block' : 'Allow only';
  return `${verb} ${FIELDS[rule.field].toLowerCase()}: ${valueWords(rule)}`;
}

export function RulesScreen({ query }: Partial<ScreenProps>) {
  const projectId = query?.get('project') ?? null;
  const [adding, setAdding] = useState(false);
  const [changing, setChanging] = useState<Rule | null>(null);
  const [saved, setSaved] = useState<RuleChange | null>(null);
  const rules = useRequest(
    (signal) => unwrap(engine.GET('/api/v1/catalogue/rules', { signal })),
    [],
  );
  const reload = () => 'reload' in rules && rules.reload();
  const add = (
    <Button variant="primary" icon="add" onClick={() => setAdding(true)}>
      Add rule
    </Button>
  );

  async function change(rule: Rule) {
    const path = { params: { path: { rule_id: rule.id } } };
    setSaved(
      await unwrap(
        rule.lifted
          ? engine.POST('/api/v1/catalogue/rules/{rule_id}/restore', path)
          : engine.DELETE('/api/v1/catalogue/rules/{rule_id}', path),
      ),
    );
    reload();
  }

  return (
    <div className="nx-stack">
      <PageHeader
        title="Rules for models"
        trail={<Link to="/catalogue">Model catalogue</Link>}
        actions={add}
      >
        A blocked model cannot be chosen, downloaded, trained or served. When two rules disagree,
        the block wins. A run that has already started may finish.
      </PageHeader>
      {saved && (
        <Notice tone="good" title="The rule was changed, and the activity log has it.">
          <Affected change={saved} />
        </Notice>
      )}
      <Card title="Rules">
        <Load
          state={rules}
          loadingLabel="Loading rules"
          isEmpty={(list) => list.length === 0}
          whenEmpty={
            <EmptyState title="No rules yet" action={add}>
              Without a rule, only the terms of each model decide.
            </EmptyState>
          }
        >
          {(list) => (
            <DataTable
              label="Rules"
              layout="fit"
              rows={list}
              rowId={(row) => row.id}
              columns={[
                { id: 'rule', header: 'Rule', cell: ruleWords, grow: 2, minWidth: 14 },
                {
                  id: 'scope',
                  header: 'Counts for',
                  cell: (row) => [SCOPES[row.scope_kind], row.scope_id].filter(Boolean).join(' '),
                },
                {
                  id: 'reason',
                  header: 'Reason',
                  cell: (row) => row.reason,
                  grow: 3,
                  minWidth: 14,
                },
                {
                  id: 'state',
                  header: 'State',
                  cell: (row) =>
                    row.lifted ? (
                      <StatusLabel tone="quiet">Lifted</StatusLabel>
                    ) : (
                      <StatusLabel tone="info">
                        {row.built_in ? 'Counts, came with the app' : 'Counts'}
                      </StatusLabel>
                    ),
                },
                {
                  id: 'action',
                  header: 'Action',
                  cell: (row) => (
                    <Button size="small" onClick={() => setChanging(row)}>
                      {row.lifted ? 'Bring back' : row.built_in ? 'Lift rule' : 'Remove rule'}
                    </Button>
                  ),
                },
              ]}
            />
          )}
        </Load>
      </Card>
      <Dialog open={adding} title="Add a rule" onClose={() => setAdding(false)}>
        <RuleForm
          projectId={projectId}
          onCancel={() => setAdding(false)}
          onSaved={(result) => {
            setAdding(false);
            setSaved(result);
            reload();
          }}
        />
      </Dialog>
      <ConfirmDialog
        open={changing !== null}
        title={changing?.lifted ? 'Bring this rule back?' : 'Remove this rule?'}
        confirmLabel={changing?.lifted ? 'Bring back' : 'Remove rule'}
        onClose={() => setChanging(null)}
        onConfirm={async () => {
          if (changing) await change(changing);
        }}
      >
        {changing && <p>{ruleWords(changing)}</p>}
        <p>It counts at once for every new use of a model. The activity log notes the change.</p>
      </ConfirmDialog>
    </div>
  );
}

function Affected({ change }: { change: RuleChange }) {
  const lines = new Set(change.affected.map((line) => line.line_id));
  if (lines.size === 0) return <p>No model line that has used a model until now is affected.</p>;
  return (
    <>
      <p>{plural(lines.size, 'model line is', 'model lines are')} affected:</p>
      <ul>
        {change.affected.map((line) => (
          <li key={`${line.line_id} ${line.model_id} ${line.purpose}`}>
            {line.line_name}: {line.model_id} as {PURPOSES[line.purpose].title.toLowerCase()} is now{' '}
            {line.after === 'allowed' ? 'allowed' : 'refused'}
          </li>
        ))}
      </ul>
    </>
  );
}

function RuleForm(props: {
  projectId: string | null;
  onSaved: (change: RuleChange) => void;
  onCancel: () => void;
}) {
  const { projectId, onSaved, onCancel } = props;
  const choices = useRequest(async (signal) => {
    const [facets, models] = await Promise.all([
      unwrap(engine.GET('/api/v1/catalogue/facets', { signal })),
      unwrap(
        engine.GET('/api/v1/catalogue/models', {
          signal,
          params: { query: { include_blocked: true } },
        }),
      ),
    ]);
    return { ...facets, models: models.items };
  }, []);
  const form = useForm({
    initial: {
      effect: 'block' as Rule['effect'],
      field: 'licence' as RuleField,
      value: '',
      scope: (projectId ? 'project' : 'workspace') as ScopeKind,
      unit: '',
      reason: '',
    },
    validate: (values) => ({
      value: values.value ? null : 'Choose what the rule is about.',
      unit: values.scope === 'business_unit' && !values.unit.trim() ? 'Enter its name.' : null,
      reason: values.reason.trim() ? null : 'Say why in one line. Everyone who is refused sees it.',
    }),
    onSubmit: async () => {
      onSaved(await unwrap(engine.POST('/api/v1/catalogue/rules', { body: body() })));
    },
  });
  const { values } = form;

  function body(): NewRule {
    const id = {
      workspace: null,
      business_unit: values.unit.trim(),
      project: projectId,
      line: null,
    };
    return {
      effect: values.effect,
      field: values.field,
      value: values.value,
      reason: values.reason.trim() || 'Not given yet',
      scope: { kind: values.scope, id: id[values.scope] },
    };
  }

  const ready = Boolean(values.value) && (values.scope !== 'business_unit' || values.unit.trim());
  const [preview, setPreview] = useState<RuleChange | null>(null);
  const [problem, setProblem] = useState<Problem | null>(null);
  const { effect, field, value, scope, unit } = values;
  // biome-ignore lint/correctness/useExhaustiveDependencies: the reason does not change what a rule affects
  useEffect(() => {
    setPreview(null);
    setProblem(null);
    if (!ready) return;
    let current = true;
    unwrap(engine.POST('/api/v1/catalogue/rules/preview', { body: body() })).then(
      (change) => current && setPreview(change),
      (error: unknown) => current && setProblem(toProblem(error)),
    );
    return () => {
      current = false;
    };
  }, [effect, field, value, scope, unit]);

  return (
    <Load state={choices} loadingLabel="Loading the choices">
      {(facets) => {
        const options = {
          model: facets.models.map((model) => ({ value: model.id, label: model.name })),
          licence: facets.licences.map((name) => ({ value: name, label: name })),
          publisher: facets.publishers.map((name) => ({ value: name, label: name })),
          origin: facets.origins.map((code) => ({ value: code, label: countryName(code) })),
        }[field];
        return (
          <Form form={form} submitLabel="Add rule" onCancel={onCancel}>
            <RadioField
              label="What the rule does"
              inline
              {...form.field('effect')}
              options={[
                { value: 'block', label: 'Block' },
                { value: 'allow', label: 'Allow only' },
              ]}
            />
            <SelectField<RuleField>
              label="By"
              {...form.field('field')}
              onChange={(next) => {
                form.set('field', next);
                form.set('value', '');
              }}
              options={(Object.keys(FIELDS) as RuleField[]).map((key) => ({
                value: key,
                label: FIELDS[key],
              }))}
            />
            <SelectField<string>
              label={FIELDS[field]}
              placeholder="Choose one"
              {...form.field('value')}
              options={options}
            />
            <SelectField<ScopeKind>
              label="Counts for"
              {...form.field('scope')}
              options={[
                { value: 'workspace', label: 'The whole workspace' },
                { value: 'business_unit', label: 'One business unit' },
                ...(projectId ? [{ value: 'project' as const, label: 'This project' }] : []),
              ]}
            />
            {scope === 'business_unit' && (
              <TextField
                label="Business unit"
                hint="Write it as in the project."
                maxLength={200}
                {...form.field('unit')}
              />
            )}
            <TextField
              label="Reason"
              hint="Everyone who is refused sees it."
              maxLength={300}
              {...form.field('reason')}
            />
            {effect === 'allow' && (
              <Notice tone="info">
                From then on, only models on the list of allowed values may be used here. Add one
                rule for each allowed value.
              </Notice>
            )}
            <div role="status">
              {preview && (
                <Notice
                  tone={preview.affected.length > 0 ? 'warn' : 'info'}
                  title="What it changes"
                >
                  <Affected change={preview} />
                </Notice>
              )}
            </div>
            {problem && <ErrorState problem={problem} compact />}
          </Form>
        );
      }}
    </Load>
  );
}
