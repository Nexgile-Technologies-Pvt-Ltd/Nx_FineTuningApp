/** Enter a request and see the decision with its reasons. Nothing is sent. */
import { type Schemas, unwrap } from '@nexgile/api-client';
import {
  Card,
  CheckboxField,
  EmptyState,
  Form,
  KeyValueList,
  Load,
  NumberField,
  Notice,
  parseNumber,
  SelectField,
  TextField,
  UnsavedProvider,
  useForm,
  useRequest,
} from '@nexgile/ui';
import { useState } from 'react';
import { engine } from '../../app/engine';
import { CandidatesTable, decisionFacts } from './CandidatesTable';
import type { Policy } from './policy';
import type { Agent } from './words';

type Result = Schemas['RouteTrialResult'];
/** What stands in this form is only tried. Leaving the screen needs no question. */
const NOTHING_TO_SAVE = { set: () => {} };

export function TestField(props: { policy: Policy; useDraft?: boolean }) {
  const agents = useRequest(
    (signal) => unwrap(engine.GET('/api/v1/router/agents', { signal })),
    [],
  );
  return (
    <Card title="Try a request">
      <Load
        state={agents}
        loadingLabel="Loading the agents"
        isEmpty={(list) => list.length === 0}
        whenEmpty={
          <EmptyState title="No agent yet">
            Add an agent first. Its usual model is a part of each decision.
          </EmptyState>
        }
      >
        {(list) => (
          <UnsavedProvider registry={NOTHING_TO_SAVE}>
            <Trial agents={list} {...props} />
          </UnsavedProvider>
        )}
      </Load>
    </Card>
  );
}

function Trial(props: { agents: Agent[]; policy: Policy; useDraft?: boolean }) {
  const { agents, policy, useDraft = false } = props;
  const [result, setResult] = useState<Result | null>(null);
  const form = useForm({
    initial: {
      agent_id: agents[0]?.agent.id ?? '',
      task: '',
      data_class: '',
      region: '',
      user_group: '',
      conversation: '',
      input_tokens: '',
      has_tools: false,
      key_id: '',
    },
    validate: (values) => ({
      input_tokens:
        values.input_tokens.trim() && !((parseNumber(values.input_tokens) ?? -1) >= 0)
          ? 'Enter a whole number.'
          : null,
    }),
    onSubmit: async (values) => {
      const tokens = parseNumber(values.input_tokens);
      const body = {
        agent_id: values.agent_id,
        task: values.task.trim() || null,
        data_class: values.data_class || null,
        region: values.region || null,
        user_group: values.user_group || null,
        conversation: values.conversation.trim() || null,
        input_tokens: tokens === null ? null : Math.round(tokens),
        has_tools: values.has_tools,
        key_id: values.key_id || null,
        use_draft: useDraft,
      };
      setResult(null);
      setResult(await unwrap(engine.POST('/api/v1/router/policy/try', { body })));
    },
  });
  const said = (list: readonly string[]) => [
    { value: '', label: 'Not said' },
    ...list.map((value) => ({ value, label: value })),
  ];
  const keys = agents
    .find((agent) => agent.agent.id === form.values.agent_id)
    ?.keys.filter((key) => !key.revoked_at);
  return (
    <div className="nx-stack">
      <Form form={form} submitLabel="Show the decision">
        <SelectField
          label="Agent"
          options={agents.map((agent) => ({ value: agent.agent.id, label: agent.agent.name }))}
          {...form.field('agent_id')}
        />
        <TextField
          label="Task that the agent names"
          optional
          hint={
            policy.tasks.length > 0
              ? `The policy knows: ${policy.tasks.map((task) => task.name).join(', ')}.`
              : 'The policy knows no task yet.'
          }
          {...form.field('task')}
        />
        {policy.data_classes.length > 0 && (
          <SelectField
            label="Data class"
            options={said(policy.data_classes)}
            {...form.field('data_class')}
          />
        )}
        {policy.regions.length > 0 && (
          <SelectField label="Region" options={said(policy.regions)} {...form.field('region')} />
        )}
        {policy.user_groups.length > 0 && (
          <SelectField
            label="User group"
            options={said(policy.user_groups)}
            {...form.field('user_group')}
          />
        )}
        <TextField
          label="Conversation"
          optional
          hint="While a task moves in steps, a conversation stays with one model."
          {...form.field('conversation')}
        />
        <NumberField
          label="Length of the request"
          unit="tokens"
          optional
          hint="For the comparison of prices."
          {...form.field('input_tokens')}
        />
        <CheckboxField label="The request offers tools" {...form.check('has_tools')} />
        {keys?.some((key) => key.tasks) && (
          <SelectField
            label="Key"
            hint="A key can be for some tasks only."
            options={[
              { value: '', label: 'A key for every task' },
              ...keys.map((key) => ({
                value: key.id,
                label: `…${key.ending}${key.tasks ? ` for ${key.tasks.join(', ')}` : ''}`,
              })),
            ]}
            {...form.field('key_id')}
          />
        )}
      </Form>
      {result && <DecisionView result={result} />}
    </div>
  );
}

function hardCaseFact({ hard_case: hard }: Result) {
  if (!hard) return [];
  const value = hard.may_answer
    ? `“${hard.target_name}” would get it, by the rule “${hard.rule_name}”`
    : `“${hard.target_name}” may not answer it. ${hard.reason}`;
  return [{ label: 'If it is a hard case', value }];
}

function DecisionView({ result }: { result: Result }) {
  return (
    <section aria-label="The decision" className="nx-stack">
      <Notice tone={result.target_id ? 'good' : 'bad'} title={result.reason} />
      <KeyValueList items={[...decisionFacts(result), ...hardCaseFact(result)]} />
      <CandidatesTable candidates={result.candidates} />
    </section>
  );
}
