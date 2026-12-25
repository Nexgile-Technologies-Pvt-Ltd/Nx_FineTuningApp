/** Agents, the one address that each of them keeps, and their keys (SRV-1). */
import { unwrap } from '@nexgile/api-client';
import {
  Button,
  Card,
  CodeView,
  ConfirmDialog,
  DataTable,
  Dialog,
  EmptyState,
  Form,
  KeyValueList,
  Load,
  Notice,
  SelectField,
  SidePanel,
  StatusLabel,
  TextField,
  useForm,
  useRequest,
} from '@nexgile/ui';
import { useState } from 'react';
import { engine } from '../../app/engine';
import type { ScreenProps } from '../../app/feature';
import { AlertsNotice } from './AlertsScreen';
import { BudgetCard } from './BudgetCard';
import { useDecision } from './Decision';
import { GatewayCard } from './GatewayCard';
import { KeysCard } from './KeysCard';
import { EMPTY_POLICY } from './policy';
import { projectOf, RouterFrame } from './RouterFrame';
import type { Agent, SpeaksFor } from './words';

export function AgentsScreen(props: ScreenProps) {
  const projectId = projectOf(props);
  const [adding, setAdding] = useState(false);
  const [openId, setOpenId] = useState<string | null>(null);
  const agents = useRequest(
    (signal) => {
      const query = projectId ? { project_id: projectId } : {};
      return unwrap(engine.GET('/api/v1/router/agents', { params: { query }, signal }));
    },
    [projectId],
  );
  const add = (
    <Button
      variant="primary"
      icon="add"
      blockedReason={projectId ? null : 'An agent belongs to a project. Open a project first.'}
      onClick={() => setAdding(true)}
    >
      Add an agent
    </Button>
  );
  const open = agents.status === 'ready' && agents.data.find((a) => a.agent.id === openId);
  return (
    <RouterFrame active="/router" projectId={projectId} actions={add}>
      <AlertsNotice />
      <GatewayCard onChanged={agents.reload} />
      <Card title="Agents">
        <Load
          state={agents}
          loadingLabel="Loading the agents"
          isEmpty={(list) => list.length === 0}
          whenEmpty={
            <EmptyState title="No agent yet">
              An agent is a program that asks a model. It gets an address and a key here. The
              address stays the same, whatever model answers behind it.
            </EmptyState>
          }
        >
          {(list) => (
            <DataTable
              label="Agents"
              layout="fit"
              rows={list}
              rowId={(row) => row.agent.id}
              onOpenRow={(row) => setOpenId(row.agent.id)}
              columns={[
                { id: 'name', header: 'Name', cell: (row) => row.agent.name, grow: 2 },
                {
                  id: 'address',
                  header: 'Address',
                  cell: (row) => <code>{row.agent.address}</code>,
                  minWidth: 20,
                  grow: 3,
                },
                {
                  id: 'model',
                  header: 'Usual model',
                  cell: (row) => <UsualModel agent={row} />,
                  minWidth: 12,
                  grow: 2,
                },
                {
                  id: 'keys',
                  header: 'Keys',
                  cell: (row) => row.keys.filter((key) => !key.revoked_at).length,
                  align: 'end',
                  minWidth: 4,
                },
              ]}
            />
          )}
        </Load>
      </Card>
      {projectId && (
        <Dialog open={adding} title="Add an agent" onClose={() => setAdding(false)}>
          <AgentForm
            projectId={projectId}
            onCancel={() => setAdding(false)}
            onSaved={(agent) => {
              setAdding(false);
              setOpenId(agent.agent.id);
              agents.reload();
            }}
          />
        </Dialog>
      )}
      <SidePanel
        open={Boolean(open)}
        title={open ? open.agent.name : ''}
        onClose={() => setOpenId(null)}
      >
        {open && (
          <AgentDetails
            key={open.agent.id}
            agent={open}
            onChanged={agents.reload}
            onArchived={() => {
              setOpenId(null);
              agents.reload();
            }}
          />
        )}
      </SidePanel>
    </RouterFrame>
  );
}

function UsualModel({ agent }: { agent: Agent }) {
  if (agent.model === null) return <StatusLabel tone="warn">Not chosen</StatusLabel>;
  if (agent.model_problem === null) return agent.model_name;
  return (
    <StatusLabel tone="bad">
      {agent.model_name}: {agent.model_problem}
    </StatusLabel>
  );
}

function AgentForm(props: {
  projectId: string;
  agent?: Agent;
  onSaved: (agent: Agent) => void;
  onCancel?: () => void;
}) {
  const { projectId, agent, onSaved, onCancel } = props;
  const { notice, orWait } = useDecision();
  const choices = useRequest(
    async (signal) => {
      const query = { project_id: projectId };
      const [models, policy] = await Promise.all([
        unwrap(engine.GET('/api/v1/router/choices', { params: { query }, signal })),
        unwrap(engine.GET('/api/v1/router/policy', { signal })),
      ]);
      return { models, known: policy.active.version.policy ?? EMPTY_POLICY };
    },
    [projectId],
  );
  const form = useForm({
    initial: {
      name: agent?.agent.name ?? '',
      model: agent?.model ?? '',
      data_class: agent?.data_class ?? '',
      region: agent?.region ?? '',
      user_group: agent?.user_group ?? '',
      speaks_for: (agent?.speaks_for ?? '') as SpeaksFor | '',
    },
    validate: (values) => ({
      name: values.name.trim() ? null : 'Enter a name.',
      model: values.model ? null : 'Choose the model that answers now.',
    }),
    onSubmit: async (values) => {
      const body = {
        name: values.name.trim(),
        model: values.model,
        data_class: values.data_class || null,
        region: values.region || null,
        user_group: values.user_group || null,
        speaks_for: values.speaks_for || null,
      };
      const saved = agent
        ? engine.PUT('/api/v1/router/agents/{agent_id}', {
            params: { path: { agent_id: agent.agent.id } },
            body,
          })
        : engine.POST('/api/v1/router/agents', { body: { ...body, project_id: projectId } });
      const done = await orWait(unwrap(saved));
      if (done) onSaved(done);
    },
  });
  return (
    <Load
      state={choices}
      loadingLabel="Loading the models"
      isEmpty={({ models }) => models.length === 0}
      whenEmpty={
        <EmptyState title="There is no model yet">
          Add a model on the tab “Models”, or make a model line in this project.
        </EmptyState>
      }
    >
      {({ models, known }) => (
        <Form
          form={form}
          submitLabel={agent ? 'Save' : 'Add the agent'}
          {...(onCancel && { onCancel })}
        >
          {notice}
          <TextField label="Name" maxLength={200} {...form.field('name')} />
          <SelectField
            label="Usual model"
            placeholder="Choose a model"
            hint="It answers everything that no rule sends to another model. For a model line, the version that is live answers."
            options={models.map((choice) => ({
              value: choice.model,
              label: choice.ready ? choice.name : `${choice.name} (cannot answer now)`,
            }))}
            {...form.field('model')}
          />
          <FixedField
            label="Data class of all its requests"
            known={known.data_classes}
            {...form.field('data_class')}
          />
          <FixedField
            label="Region of all its requests"
            known={known.regions}
            {...form.field('region')}
          />
          <FixedField
            label="User group of all its requests"
            known={known.user_groups}
            {...form.field('user_group')}
          />
          <SelectField<SpeaksFor | ''>
            label="What this is"
            hint="A gateway that you already have, such as LiteLLM or Kong, can pass on the requests of your agents."
            options={[
              { value: '', label: 'An agent' },
              { value: 'project', label: 'A gateway for the agents of this project' },
              { value: 'all', label: 'A gateway for the agents of all projects' },
            ]}
            {...form.field('speaks_for')}
          />
        </Form>
      )}
    </Load>
  );
}

/** What the customer's own gateway has to send with each request. */
function GatewaySetup({ agent }: { agent: Agent }) {
  return (
    <Notice tone="info" title="This is a gateway. It names the agent of each request.">
      <p>
        Set the address above as the address of an OpenAI-compatible service, with a key from below.
        With each request, the gateway sends these headers:
      </p>
      <CodeView
        label="Headers"
        text={[
          'x-nx-agent: LAST PART OF THE ADDRESS OF THE AGENT, BEFORE /v1',
          'x-nx-task: NAME OF THE TASK, OR LEAVE IT OUT',
          'x-nx-signature: t=UNIX TIME IN SECONDS,v1=HMAC-SHA256 OF THESE THREE LINES, IN HEX',
          'Idempotency-Key: THE SAME VALUE WHEN IT SENDS A REQUEST AGAIN',
        ].join('\n')}
      />
      <p>
        The signature is made with the key of {agent.agent.name}. The three lines are the time, the
        agent and the task. The guide <code>gateway/guides/behind-another-gateway.md</code> has
        setups for LiteLLM, Kong, Portkey and Databricks.
      </p>
    </Notice>
  );
}

/** A value that counts for an agent whatever its requests say. */
function FixedField(props: {
  label: string;
  known: readonly string[];
  value: string;
  onChange: (value: string) => void;
}) {
  const { label, known, value, onChange } = props;
  if (known.length === 0 && !value) return null;
  const all = known.includes(value) || !value ? known : [...known, value];
  return (
    <SelectField
      label={label}
      hint="When you set it here, it counts more than what the agent says."
      options={[
        { value: '', label: 'What each request says' },
        ...all.map((one) => ({ value: one, label: one })),
      ]}
      value={value}
      onChange={onChange}
    />
  );
}

function AgentDetails(props: { agent: Agent; onChanged: () => void; onArchived: () => void }) {
  const { agent, onChanged, onArchived } = props;
  const [archiving, setArchiving] = useState(false);
  return (
    <div className="nx-stack">
      <KeyValueList items={[{ label: 'Address', value: <code>{agent.agent.address}</code> }]} />
      <p>
        The address never changes, also not with a new name or another model. Enter it in your
        program as the address of an OpenAI-compatible service, and use the model name “auto”.
      </p>
      {agent.speaks_for && <GatewaySetup agent={agent} />}
      <CodeView
        label="Example with the OpenAI library for Python"
        text={[
          'from openai import OpenAI',
          '',
          `client = OpenAI(base_url="${agent.agent.address}", api_key="THE KEY OF THIS AGENT")`,
          'answer = client.chat.completions.create(',
          '    model="auto", messages=[{"role": "user", "content": "Hello"}]',
          ')',
        ].join('\n')}
        wrap={false}
      />
      <KeysCard agent={agent} onChanged={onChanged} />
      <BudgetCard agent={agent} />
      <Card title="Name and model">
        <AgentForm projectId={agent.agent.project_id} agent={agent} onSaved={onChanged} />
      </Card>
      <Button variant="danger" onClick={() => setArchiving(true)}>
        Archive this agent
      </Button>
      <ConfirmDialog
        open={archiving}
        title={`Archive “${agent.agent.name}”?`}
        confirmLabel="Archive the agent"
        danger
        onClose={() => setArchiving(false)}
        onConfirm={async () => {
          const path = { params: { path: { agent_id: agent.agent.id } } };
          await unwrap(engine.DELETE('/api/v1/router/agents/{agent_id}', path));
          onArchived();
        }}
      >
        Its keys stop working at once. Its entries in the decision log stay, and no other agent ever
        gets its address.
      </ConfirmDialog>
    </div>
  );
}
