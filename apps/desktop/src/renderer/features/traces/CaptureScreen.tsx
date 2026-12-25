import {
  announce,
  Button,
  Card,
  CheckboxField,
  EmptyState,
  Form,
  formatDateTime,
  KeyValueList,
  Load,
  Notice,
  NumberField,
  PageHeader,
  parseNumber,
  plural,
  RadioField,
  StatusLabel,
  TextAreaField,
  useForm,
  useRequest,
} from '@nexgile/ui';
import { useState } from 'react';
import { Link } from 'react-router';
import type { ScreenProps } from '../../app/feature';
import { address, NoProject, projectOf } from './project';
import { type Agent, loadAgents, saveCapture } from './requests';

type Mode = 'off' | 'with_yes' | 'all';

const MOST_DAYS = 3650;

function modeOf(agent: Agent): Mode {
  if (!agent.settings.is_on) return 'off';
  return agent.settings.needs_yes ? 'with_yes' : 'all';
}

/** Which agents are captured. It is off for each of them until somebody switches it on. */
export function CaptureScreen(props: ScreenProps) {
  const projectId = projectOf(props);
  const state = useRequest((signal) => loadAgents(projectId ?? '', signal), [projectId]);
  if (!projectId) return <NoProject />;
  const reload = 'reload' in state ? state.reload : () => {};
  return (
    <div className="nx-stack">
      <PageHeader title="Capture" trail={<Link to={address('', projectId)}>Agent traces</Link>}>
        Capture stores requests that agents send through the gateway. It is off for each agent until
        you switch it on. An agent never waits for it. A change counts after a few seconds.
      </PageHeader>
      <Load
        state={state}
        loadingLabel="Loading the agents"
        isEmpty={(found) => found.agents.length === 0}
        whenEmpty={
          <EmptyState
            title="No agent yet"
            action={
              <Link to={`/router?project=${encodeURIComponent(projectId)}`}>Add an agent</Link>
            }
          >
            Capture works for agents that send their requests through the gateway of this app.
          </EmptyState>
        }
      >
        {(found) => (
          <>
            {found.problem && (
              <Notice tone="warn" title="Nothing is captured now">
                {found.problem}
              </Notice>
            )}
            {found.agents.map((agent) => (
              <AgentCard key={agent.agent_id} agent={agent} onSaved={reload} />
            ))}
            <HowToSayYes />
          </>
        )}
      </Load>
    </div>
  );
}

const MODE_WORDS: Record<Mode, string> = {
  off: 'Nothing is stored',
  with_yes: 'Requests that say yes are stored',
  all: 'All requests are stored',
};

function AgentCard({ agent, onSaved }: { agent: Agent; onSaved: () => void }) {
  const [open, setOpen] = useState(false);
  const { settings } = agent;
  const mode = modeOf(agent);
  if (open) {
    return (
      <Card title={agent.agent_name}>
        <CaptureForm
          agent={agent}
          onCancel={() => setOpen(false)}
          onSaved={() => {
            setOpen(false);
            onSaved();
          }}
        />
      </Card>
    );
  }
  return (
    <Card
      title={agent.agent_name}
      actions={
        <Button size="small" icon="edit" onClick={() => setOpen(true)}>
          Change
        </Button>
      }
    >
      <p>
        <StatusLabel tone={mode === 'off' ? 'quiet' : 'good'}>{MODE_WORDS[mode]}</StatusLabel>
      </p>
      {mode !== 'off' && (
        <KeyValueList
          items={[
            { label: 'Kept for', value: plural(settings.keep_days, 'day', 'days') },
            {
              label: 'May go to',
              value: settings.local_only ? 'Only models in your own systems' : 'Any model',
            },
            ...(mode === 'all' ? [{ label: 'Why all agreed', value: settings.reason }] : []),
          ]}
        />
      )}
      {agent.changed_by && agent.changed_at && (
        <p className="nx-hint">
          Changed by {agent.changed_by}, {formatDateTime(agent.changed_at)}
        </p>
      )}
    </Card>
  );
}

interface Values {
  mode: Mode;
  reason: string;
  days: string;
  localOnly: boolean;
}

function CaptureForm(props: { agent: Agent; onSaved: () => void; onCancel: () => void }) {
  const { agent, onSaved, onCancel } = props;
  const { settings } = agent;
  const form = useForm<Values>({
    initial: {
      mode: modeOf(agent),
      reason: settings.reason ?? '',
      days: String(settings.keep_days),
      localOnly: settings.local_only,
    },
    validate: ({ mode, reason, days }) => ({
      days: daysProblem(days),
      reason:
        mode === 'all' && reason.trim() === ''
          ? 'Write down why everybody who uses this agent has agreed.'
          : null,
    }),
    onSubmit: async ({ mode, reason, days, localOnly }) => {
      await saveCapture(agent.agent_id, {
        is_on: mode !== 'off',
        needs_yes: mode !== 'all',
        reason: mode === 'all' ? reason : '',
        keep_days: parseNumber(days) ?? settings.keep_days,
        local_only: localOnly,
      });
      announce(`Saved. ${MODE_WORDS[mode]}.`);
      onSaved();
    },
  });
  return (
    <Form form={form} submitLabel="Save" onCancel={onCancel}>
      <RadioField<Mode>
        label="What is stored"
        {...form.field('mode')}
        options={[
          { value: 'off', label: 'Nothing' },
          {
            value: 'with_yes',
            label: 'Requests that say yes',
            hint: 'Your agent asks the person, and marks the request. The app counts the others and keeps nothing of them.',
          },
          {
            value: 'all',
            label: 'All requests',
            hint: 'Only when everybody who uses this agent has agreed, for example in a contract. A request can still say no.',
          },
        ]}
      />
      {form.values.mode === 'all' && (
        <TextAreaField
          label="Why everybody has agreed"
          hint="It is noted in the activity log with your name."
          maxLength={300}
          {...form.field('reason')}
        />
      )}
      {form.values.mode !== 'off' && (
        <>
          <NumberField
            label="Delete each trace after"
            unit="days"
            hint="A shorter time also counts for the traces that are there. A longer one does not, because nobody agreed to it."
            {...form.field('days')}
          />
          <CheckboxField
            label="Only models in your own systems may read these texts"
            hint="Without this, a model of a provider can read them, for example to judge an answer."
            {...form.check('localOnly')}
          />
        </>
      )}
      {form.values.mode === 'off' && settings.is_on && (
        <p>The traces that are there stay until their time is over.</p>
      )}
    </Form>
  );
}

export function daysProblem(text: string): string | null {
  const days = parseNumber(text);
  return days === null || !Number.isInteger(days) || days < 1 || days > MOST_DAYS
    ? 'Write a whole number from 1 to 3,650.'
    : null;
}

function HowToSayYes() {
  return (
    <Card title="How an agent says yes or no">
      <p>
        The agent sends one more header with each request. The app never guesses: a request without
        it says nothing, and a word that the app does not know counts as no.
      </p>
      <KeyValueList
        items={[
          { label: 'x-nx-consent: yes', value: 'The person agreed.' },
          { label: 'x-nx-consent: no', value: 'This request is not stored.' },
          {
            label: 'x-nx-consent: withdrawn',
            value:
              'The person takes the yes back. Everything stored of this person and agent is deleted.',
          },
          {
            label: 'x-nx-keep-days: 14',
            value: 'Delete this request after 14 days. The shorter time counts.',
          },
        ]}
      />
      <p className="nx-hint">
        With the field <code>user</code> of the OpenAI format, the app knows which requests belong
        to one person. It stores a digest of it, never the value.
      </p>
    </Card>
  );
}
