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
  formatDateTime,
  KeyValueList,
  Load,
  Notice,
  SelectField,
  SidePanel,
  StatusLabel,
  TextField,
  toProblem,
  ErrorState,
  type Problem,
  useForm,
  useRequest,
} from '@nexgile/ui';
import { useState } from 'react';
import { engine } from '../../app/engine';
import type { ScreenProps } from '../../app/feature';
import { GatewayCard } from './GatewayCard';
import { projectOf, RouterFrame } from './RouterFrame';
import type { Agent } from './words';

export function AgentsScreen(props: ScreenProps) {
  const projectId = projectOf(props);
  const [version, setVersion] = useState(0);
  const [adding, setAdding] = useState(false);
  const [openId, setOpenId] = useState<string | null>(null);
  const agents = useRequest(
    (signal) => {
      const query = projectId ? { project_id: projectId } : {};
      return unwrap(engine.GET('/api/v1/router/agents', { params: { query }, signal }));
    },
    [projectId, version],
  );
  const reload = () => setVersion((old) => old + 1);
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
      <GatewayCard onChanged={reload} />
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
              reload();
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
            onChanged={reload}
            onArchived={() => {
              setOpenId(null);
              reload();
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
  const choices = useRequest(
    (signal) => {
      const query = { project_id: projectId };
      return unwrap(engine.GET('/api/v1/router/choices', { params: { query }, signal }));
    },
    [projectId],
  );
  const form = useForm({
    initial: { name: agent?.agent.name ?? '', model: agent?.model ?? '' },
    validate: (values) => ({
      name: values.name.trim() ? null : 'Enter a name.',
      model: values.model ? null : 'Choose the model that answers now.',
    }),
    onSubmit: async ({ name, model }) => {
      const body = {
        name: name.trim(),
        model,
        data_class: agent?.data_class ?? null,
        region: agent?.region ?? null,
        user_group: agent?.user_group ?? null,
      };
      const saved = agent
        ? engine.PUT('/api/v1/router/agents/{agent_id}', {
            params: { path: { agent_id: agent.agent.id } },
            body,
          })
        : engine.POST('/api/v1/router/agents', { body: { ...body, project_id: projectId } });
      onSaved(await unwrap(saved));
    },
  });
  return (
    <Load
      state={choices}
      loadingLabel="Loading the models"
      isEmpty={(list) => list.length === 0}
      whenEmpty={
        <EmptyState title="There is no model yet">
          Add a model on the tab “Models”, or make a model line in this project.
        </EmptyState>
      }
    >
      {(list) => (
        <Form
          form={form}
          submitLabel={agent ? 'Save' : 'Add the agent'}
          {...(onCancel && { onCancel })}
        >
          <TextField label="Name" maxLength={200} {...form.field('name')} />
          <SelectField
            label="Usual model"
            placeholder="Choose a model"
            hint="It answers everything that no rule sends to another model. For a model line, the version that is live answers."
            options={list.map((choice) => ({
              value: choice.model,
              label: choice.ready ? choice.name : `${choice.name} (cannot answer now)`,
            }))}
            {...form.field('model')}
          />
        </Form>
      )}
    </Load>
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
      <Keys agent={agent} onChanged={onChanged} />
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

function Keys({ agent, onChanged }: { agent: Agent; onChanged: () => void }) {
  const [key, setKey] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [problem, setProblem] = useState<Problem | null>(null);
  const [revoking, setRevoking] = useState<Agent['keys'][number] | null>(null);

  async function issue() {
    setBusy(true);
    setProblem(null);
    try {
      const path = { path: { agent_id: agent.agent.id } };
      const issued = await unwrap(
        engine.POST('/api/v1/router/agents/{agent_id}/keys', { params: path, body: {} }),
      );
      setKey(issued.key);
      onChanged();
    } catch (error) {
      setProblem(toProblem(error));
    } finally {
      setBusy(false);
    }
  }

  return (
    <Card
      title="Keys"
      actions={
        <Button icon="add" busy={busy} onClick={issue}>
          Make a key
        </Button>
      }
    >
      <div className="nx-stack">
        {problem && <ErrorState problem={problem} compact />}
        {key && (
          <Notice tone="warn" title="Copy this key now. The app does not keep it.">
            <CodeView label="New key" text={key} />
            <Button onClick={() => setKey(null)}>I have stored it</Button>
          </Notice>
        )}
        <DataTable
          label={`Keys of ${agent.agent.name}`}
          layout="fit"
          rows={agent.keys}
          rowId={(row) => row.id}
          whenEmpty={<EmptyState title="No key yet">Without a key, nobody can ask.</EmptyState>}
          columns={[
            { id: 'ending', header: 'Key', cell: (row) => <code>…{row.ending}</code> },
            { id: 'made', header: 'Made on', cell: (row) => formatDateTime(row.created_at) },
            {
              id: 'state',
              header: 'State',
              cell: (row) =>
                row.revoked_at ? (
                  <StatusLabel tone="quiet">Taken back</StatusLabel>
                ) : (
                  <Button size="small" onClick={() => setRevoking(row)}>
                    Take back
                  </Button>
                ),
            },
          ]}
        />
      </div>
      <ConfirmDialog
        open={revoking !== null}
        title={`Take back the key that ends in “${revoking?.ending ?? ''}”?`}
        confirmLabel="Take back the key"
        danger
        onClose={() => setRevoking(null)}
        onConfirm={async () => {
          if (!revoking) return;
          const path = { params: { path: { key_id: revoking.id } } };
          await unwrap(engine.DELETE('/api/v1/router/keys/{key_id}', path));
          setRevoking(null);
          onChanged();
        }}
      >
        Programs that use it get an error from their next request on.
      </ConfirmDialog>
    </Card>
  );
}
