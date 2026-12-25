import {
  Button,
  Card,
  type Column,
  DataTable,
  EmptyState,
  formatDate,
  formatDateTime,
  Notice,
  PageHeader,
  plural,
  SelectField,
  Toolbar,
  useCursorRows,
  useRequest,
} from '@nexgile/ui';
import { useState } from 'react';
import { Link, useNavigate } from 'react-router';
import type { ScreenProps } from '../../app/feature';
import { address, NoProject, projectOf } from './project';
import {
  loadAgents,
  loadNumbers,
  loadTraces,
  type Numbers,
  type Origin,
  type State,
  type TraceSummary,
} from './requests';
import { LeftOutList, ORIGINS, StateLabel, STATES } from './words';

const columns: Array<Column<TraceSummary>> = [
  { id: 'at', header: 'When', cell: (row) => formatDateTime(row.at), minWidth: 10 },
  {
    id: 'question',
    header: 'Question',
    cell: (row) => <span dir="auto">{row.question || 'No text'}</span>,
    minWidth: 14,
    grow: 3,
  },
  {
    id: 'answer',
    header: 'Answer',
    cell: (row) => (
      <span dir="auto">{row.answer || (row.state === 'failed' ? '' : 'Called a tool')}</span>
    ),
    minWidth: 12,
    grow: 3,
  },
  { id: 'state', header: 'State', cell: (row) => <StateLabel state={row.state} />, minWidth: 8 },
  { id: 'origin', header: 'From', cell: (row) => ORIGINS[row.origin], minWidth: 7 },
  {
    id: 'until',
    header: 'Deleted on',
    cell: (row) => formatDate(row.keep_until),
    minWidth: 8,
  },
];

/** The requests of agents that were stored, and why others were not. */
export function TracesScreen(props: ScreenProps) {
  const projectId = projectOf(props);
  return projectId ? <Traces projectId={projectId} /> : <NoProject />;
}

function Traces({ projectId }: { projectId: string }) {
  const navigate = useNavigate();
  const [agentId, setAgentId] = useState('all');
  const [state, setState] = useState<State | 'all'>('all');
  const [origin, setOrigin] = useState<Origin | 'all'>('all');
  const agent = agentId === 'all' ? null : agentId;
  const agents = useRequest((signal) => loadAgents(projectId, signal), [projectId]);
  const numbers = useRequest((signal) => loadNumbers(projectId, agent, signal), [projectId, agent]);
  const rows = useCursorRows<TraceSummary>(
    (at) =>
      loadTraces(
        {
          projectId,
          agentId: agent,
          state: state === 'all' ? null : state,
          origin: origin === 'all' ? null : origin,
        },
        at,
      ),
    [projectId, agent, state, origin],
  );
  const filtered = agentId !== 'all' || state !== 'all' || origin !== 'all';
  return (
    <div className="nx-stack">
      <PageHeader
        title="Agent traces"
        actions={
          <>
            <Link to={address('/capture', projectId)}>Choose what is captured</Link>
            <Link to={address('/import', projectId)}>Import a file</Link>
          </>
        }
      >
        A trace is one request of an agent and the answer it got. The app removes the personal data
        that it finds before it stores anything. It can miss some, such as a rare name.
      </PageHeader>
      {numbers.status === 'ready' && <Totals numbers={numbers.data} projectId={projectId} />}
      <Toolbar label="Filters">
        <SelectField
          label="Agent"
          value={agentId}
          onChange={setAgentId}
          options={[
            { value: 'all', label: 'All agents' },
            ...(agents.status === 'ready' ? agents.data.agents : []).map((it) => ({
              value: it.agent_id,
              label: it.agent_name,
            })),
          ]}
        />
        <SelectField<State | 'all'>
          label="State"
          value={state}
          onChange={setState}
          options={[
            { value: 'all', label: 'All states' },
            ...(Object.keys(STATES) as State[]).map((value) => ({ value, label: STATES[value] })),
          ]}
        />
        <SelectField<Origin | 'all'>
          label="From"
          value={origin}
          onChange={setOrigin}
          options={[
            { value: 'all', label: 'Everywhere' },
            ...(Object.keys(ORIGINS) as Origin[]).map((value) => ({
              value,
              label: ORIGINS[value],
            })),
          ]}
        />
      </Toolbar>
      <DataTable
        label="Traces"
        columns={columns}
        rows={rows}
        rowId={(row) => row.id}
        onOpenRow={(row) => navigate(address(`/items/${row.id}`, projectId))}
        whenEmpty={
          filtered ? (
            <EmptyState
              title="No trace matches"
              action={
                <Button
                  onClick={() => {
                    setAgentId('all');
                    setState('all');
                    setOrigin('all');
                  }}
                >
                  Clear the filters
                </Button>
              }
            />
          ) : (
            <EmptyState
              title="No traces yet"
              action={<Link to={address('/capture', projectId)}>Choose what is captured</Link>}
            >
              Traces show where a model is weak. The app stores a request only when the person
              agreed.
            </EmptyState>
          )
        }
      />
    </div>
  );
}

function Totals({ numbers, projectId }: { numbers: Numbers; projectId: string }) {
  const left = Object.values(numbers.left_out).reduce((sum, count) => sum + (count ?? 0), 0);
  return (
    <>
      {numbers.why_none && (
        <Notice
          tone="info"
          title="No new traces come from the gateway now"
          action={<Link to={address('/capture', projectId)}>Look at capture</Link>}
        >
          {numbers.why_none}
        </Notice>
      )}
      {left > 0 && (
        <Card title={`${plural(left, 'request was', 'requests were')} not stored`}>
          <LeftOutList counts={numbers.left_out} />
          <p className="nx-hint">Only these numbers are kept. Nothing else is known of them.</p>
        </Card>
      )}
    </>
  );
}
