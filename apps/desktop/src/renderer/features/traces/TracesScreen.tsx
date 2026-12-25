import {
  Button,
  Card,
  type Column,
  DataTable,
  Dialog,
  EmptyState,
  ErrorState,
  formatDateTime,
  Notice,
  PageHeader,
  plural,
  useCursorRows,
  useRequest,
} from '@nexgile/ui';
import { useRef, useState } from 'react';
import { Link, useNavigate, useSearchParams } from 'react-router';
import type { ScreenProps } from '../../app/feature';
import { useRights } from '../../app/rights';
import { CasesCard } from './CasesCard';
import { FilterBar } from './FilterBar';
import { filterOf, inWords, withFilter } from './filter';
import { useNames } from './names';
import { OpinionLabel } from './opinionWords';
import { address, NoProject, projectOf } from './project';
import { type Filter, loadNumbers, loadTraces, type Numbers, type TraceSummary } from './requests';
import { RewriteDialog } from './RewriteForm';
import { SampleForm } from './SampleForm';
import { useAssign } from './useAssign';
import { Views } from './Views';
import { LeftOutList, SideLabel, StateLabel } from './words';
import './traces.css';

const columns: Array<Column<TraceSummary>> = [
  {
    id: 'question',
    header: 'Question',
    cell: (row) => <span dir="auto">{row.question || 'No text'}</span>,
    minWidth: 9,
    grow: 3,
  },
  {
    id: 'answer',
    header: 'Answer',
    cell: (row) => (
      <span dir="auto">{row.answer || (row.state === 'failed' ? '' : 'Called a tool')}</span>
    ),
    minWidth: 8,
    grow: 3,
  },
  { id: 'state', header: 'State', cell: (row) => <StateLabel state={row.state} />, minWidth: 8 },
  { id: 'side', header: 'Use', cell: (row) => <SideLabel side={row.side} />, minWidth: 8 },
  {
    id: 'opinion',
    header: 'Rating',
    cell: (row) => row.opinion && <OpinionLabel opinion={row.opinion} />,
    minWidth: 9,
  },
  { id: 'at', header: 'When', cell: (row) => formatDateTime(row.at), minWidth: 12 },
];

/** The requests of agents that were stored, and why others were not. */
export function TracesScreen(props: ScreenProps) {
  const projectId = projectOf(props);
  return projectId ? <Traces projectId={projectId} /> : <NoProject />;
}

function Traces({ projectId }: { projectId: string }) {
  const navigate = useNavigate();
  const can = useRights();
  const [query, setQuery] = useSearchParams();
  const filter = filterOf(query);
  const setFilter = (next: Filter) => setQuery((now) => withFilter(now, next), { replace: true });
  const key = withFilter(new URLSearchParams(), filter).toString();
  const agent = filter.agent_id ?? null;
  const names = useNames(projectId);
  const numbers = useRequest((signal) => loadNumbers(projectId, agent, signal), [projectId, agent]);
  /** The conversation of each row that was shown, because a use is given to all of it. */
  const caseOf = useRef(new Map<string, string>());
  const rows = useCursorRows<TraceSummary>(
    async (at) => {
      const page = await loadTraces(projectId, filter, at);
      for (const row of page.items) caseOf.current.set(row.id, row.case_id);
      return page;
    },
    [projectId, key],
  );
  const [selected, setSelected] = useState<ReadonlySet<string>>(new Set());
  const [round, setRound] = useState(0);
  const [sampling, setSampling] = useState(false);
  const [asking, setAsking] = useState(false);
  const mayBuild = can('build', projectId);
  const assign = useAssign(
    projectId,
    () => ({ case_ids: [...new Set([...selected].flatMap((id) => caseOf.current.get(id) ?? []))] }),
    () => {
      setSelected(new Set());
      setRound((now) => now + 1);
      rows.reload();
    },
  );
  return (
    <div className="nx-stack">
      <PageHeader
        title="Agent traces"
        actions={
          <>
            <Link to={address('/capture', projectId)}>Choose what is captured</Link>
            <Link to={address('/import', projectId)}>Import a file</Link>
            <Link to={address('/samples', projectId)}>Samples</Link>
            <Link to={address('/review', projectId)}>Review</Link>
            <Link to={address('/themes', projectId)}>What goes wrong</Link>
          </>
        }
      >
        A trace is one request of an agent and the answer it got. The app removes the personal data
        that it finds before it stores anything. It can miss some, such as a rare name.
      </PageHeader>
      {numbers.status === 'ready' && <Totals numbers={numbers.data} projectId={projectId} />}
      <CasesCard projectId={projectId} round={round} />
      <FilterBar filter={filter} onChange={setFilter} agents={names.list} choices={names.choices} />
      <div className="traces-buttons">
        <Views
          projectId={projectId}
          filter={filter}
          onOpen={setFilter}
          canChange={mayBuild}
          names={names}
        />
        {mayBuild && rows.count > 0 && (
          <Button onClick={() => setSampling(true)}>Take a sample</Button>
        )}
      </div>
      {assign.problem && <ErrorState problem={assign.problem} compact />}
      {assign.said && <Notice tone="good" title={assign.said} />}
      <DataTable
        label="Traces"
        columns={columns}
        rows={rows}
        rowId={(row) => row.id}
        onOpenRow={(row) => navigate(address(`/items/${row.id}`, projectId))}
        {...(mayBuild
          ? {
              selected,
              onSelectedChange: setSelected,
              selectionActions: (
                <>
                  {assign.buttons('small')}
                  <Button size="small" onClick={() => setAsking(true)}>
                    Ask a teacher
                  </Button>
                </>
              ),
            }
          : {})}
        whenEmpty={
          key ? (
            <EmptyState title="No trace matches">Change the filters, or clear them.</EmptyState>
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
      <RewriteDialog
        open={asking}
        projectId={projectId}
        chosen={{ trace_ids: [...selected] }}
        count={selected.size}
        onClose={() => setAsking(false)}
        onStarted={(run) => navigate(address(`/rewrites/${run.id}`, projectId))}
      />
      <Dialog open={sampling} title="Take a sample" onClose={() => setSampling(false)}>
        <SampleForm
          projectId={projectId}
          filter={filter}
          words={inWords({ ...filter, sides: [] }, names)}
          onMade={(sample) => navigate(address(`/samples/${sample.id}`, projectId))}
          onCancel={() => setSampling(false)}
        />
      </Dialog>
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
